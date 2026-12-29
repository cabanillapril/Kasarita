import io
import logging
import os
import re
import secrets
import sqlite3
import time
import sys
import wave
from datetime import date
from array import array
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
import httpx
from pydantic import BaseModel, Field
import json
from starlette.concurrency import run_in_threadpool
from typing import Any, Optional
from dotenv import load_dotenv
from xml.sax.saxutils import escape
from .mcp import (
    call_tool,
    get_tasks,
    get_schedule,
    initialize_database,
    interpret_command,
    format_calendar_date,
    TOOL_DEFINITIONS,
    OPENAI_TOOL_DEFINITIONS,
    clean_for_speech,
    add_memory_message,
    get_memory_messages,
    clear_memory,
    enroll_chip,
    verify_chip,
    use_supabase,
    get_audio_settings,
    save_audio_settings,
    DEFAULT_TTS_RATE,
    TTS_RATES,
    get_study_progress,
    save_study_progress,
    save_voice_note,
    get_voice_notes,
    get_voice_note,
    delete_voice_note,
)

load_dotenv()
if not use_supabase():
    initialize_database()
logger = logging.getLogger("uvicorn.error")
TTS_SAMPLE_RATE = 16000
PIPER_LENGTH_SCALES = {"slow": 1.15, "fast": 0.85}

SYSTEM_PROMPT = (
    "You are Kasarita, a friendly, warm, and concise AI study companion and voice assistant for students. "
    "Guidelines: "
    "1. Speak naturally in conversational, friendly English. "
    "2. Keep your answers brief and punchy, usually in 1 to 3 short sentences. Avoid long lectures or essays. "
    "3. NEVER use markdown symbols, asterisks (*), hashtags (#), dashes (-), bullet points, numbered lists, backticks, or robotic formatting. "
    "4. Your response will be read aloud by Text-To-Speech (TTS), so make every word sound natural when spoken out loud. "
    "5. Maintain context from previous turns in our conversation. "
    "6. Finish every response with complete sentences and natural punctuation; never stop mid-sentence."
)


# ── WebSocket connection manager ──────────────────────────────────────────────
class ConnectionManager:
    def __init__(self):
        self.active: list[WebSocket] = []

    async def connect(self, ws: WebSocket):
        await ws.accept()
        self.active.append(ws)

    def disconnect(self, ws: WebSocket):
        self.active = [w for w in self.active if w is not ws]

    async def broadcast(self, payload: dict):
        dead: list[WebSocket] = []
        for ws in self.active:
            try:
                await ws.send_text(json.dumps(payload))
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)

manager = ConnectionManager()
# ─────────────────────────────────────────────────────────────────────────────

app = FastAPI(title="Kasarita Backend", version="0.1.0")
chip_login_challenges: dict[str, dict[str, Any]] = {}
chip_auth_sessions: dict[str, dict[str, Any]] = {}
active_device_user: Optional[dict[str, Any]] = None

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

class ChatRequest(BaseModel):
    text: str
    device_id: Optional[str] = None
    session_id: Optional[str] = None

class ChatResponse(BaseModel):
    reply: str
    status: str
    intent: str
    device_id: Optional[str] = None

class AskRequest(BaseModel):
    question: str
    device_id: Optional[str] = None
    session_id: Optional[str] = None

class AskResponse(BaseModel):
    status: str
    answer: str
    device_id: Optional[str] = None

class TTSRequest(BaseModel):
    text: str = Field(min_length=1, max_length=600)

class AudioSettingsRequest(BaseModel):
    speaker_volume: Optional[int] = Field(default=None, ge=0, le=100)
    tts_voice: Optional[str] = Field(default=None, min_length=1, max_length=100)
    tts_rate: Optional[str] = Field(default=None, min_length=1, max_length=10)

class TTSNotConfiguredError(RuntimeError):
    pass

class AudioResponse(BaseModel):
    status: str
    message: str
    bytes_received: int
    transcript: Optional[str] = None
    answer: Optional[str] = None
    action: Optional[dict[str, Any]] = None
    device_id: Optional[str] = None

class ToolCallRequest(BaseModel):
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)

class TaskRequest(BaseModel):
    arguments: dict[str, Any] = Field(default_factory=dict)

class ReminderRequest(BaseModel):
    title: str = Field(min_length=1, max_length=500)
    remind_at: Optional[str] = None


def apply_speaker_volume(pcm_audio: bytes, speaker_volume: int) -> bytes:
    if speaker_volume == 100:
        return pcm_audio

    samples = array("h")
    samples.frombytes(pcm_audio)
    if sys.byteorder != "little":
        samples.byteswap()
    scale = speaker_volume / 100
    for index, sample in enumerate(samples):
        samples[index] = round(sample * scale)
    if sys.byteorder != "little":
        samples.byteswap()
    return samples.tobytes()


async def request_ai_completion(base_url: str, payload: dict[str, Any]) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=45) as client:
        for token_limit in (512, 768):
            request_payload = {**payload, "max_tokens": token_limit}
            response = await client.post(
                f"{base_url}/chat/completions",
                headers={"Authorization": f"******"},
                json=request_payload,
            )
            response.raise_for_status()
            completion = response.json()
            choice = completion["choices"][0]
            if choice.get("finish_reason") != "length" or token_limit == 768:
                return choice
            logger.warning(
                "AI response reached its %s-token limit; retrying with a larger limit.",
                token_limit,
            )
    raise RuntimeError("AI response could not be completed.")


def ensure_terminal_punctuation(text: str) -> str:
    text = text.rstrip()
    if text and text[-1] not in ".!?":
        return f"{text}."
    return text


async def _invoke_ai_tutor(question: str, session_id: str = "default", user_id: Optional[str] = None) -> tuple[str, str]:
    import inspect
    try:
        sig = inspect.signature(ask_ai_tutor)
        if len(sig.parameters) == 1:
            return await ask_ai_tutor(question)
        return await ask_ai_tutor(question, session_id=session_id, user_id=user_id)
    except Exception:
        return await ask_ai_tutor(question)


async def _generate_voice_note_content(system_prompt: str, transcript: str, max_tokens: int = 1200) -> str:
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise HTTPException(status_code=503, detail="AI generation is not configured. Set OPENAI_API_KEY in the backend environment.")

    base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    model = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": transcript},
        ],
        "temperature": 0.2,
        "max_tokens": max_tokens,
    }
    try:
        async with httpx.AsyncClient(timeout=45) as client:
            response = await client.post(
                f"{base_url}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json=payload,
            )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
    except httpx.HTTPStatusError as error:
        logger.warning("Voice-note AI generation failed with HTTP %s.", error.response.status_code)
        raise HTTPException(
            status_code=502,
            detail=f"The AI provider returned HTTP {error.response.status_code}.",
        ) from error
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as error:
        logger.warning("Could not generate voice-note content: %s", error)
        raise HTTPException(status_code=502, detail="Could not generate content from this voice note.") from error

    if not isinstance(content, str) or not content.strip():
        raise HTTPException(status_code=502, detail="The AI provider returned an empty response.")
    return content.strip()


def _voice_note_for_user(user_id: str, note_id: str) -> dict[str, Any]:
    try:
        note = get_voice_note(user_id, note_id)
    except ValueError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    if not note:
        raise HTTPException(status_code=404, detail="Voice note not found.")
    return note


def _parse_voice_note_request(transcript: str) -> tuple[bool, str]:
    match = re.match(
        r"^\s*(?:please\s+)?save\s+(?:this|that)\s+as\s+a\s+voice\s+note\b\s*[:,;-]?\s*(.*)$",
        transcript,
        flags=re.IGNORECASE,
    )
    if not match:
        return False, ""
    content = re.sub(r"^(?:about|that says|saying)\s+", "", match.group(1).strip(), flags=re.IGNORECASE)
    return True, content


async def generate_voice_note_task_suggestions(note: dict[str, Any]) -> list[dict[str, Any]]:
    system_prompt = (
        "Extract actionable tasks from the supplied student voice note. "
        "Return only a JSON object with a 'tasks' array. Each task must have title, subject, priority, and due_date. "
        "Use concise titles; subject may be General; priority must be low, medium, or high; due_date must be YYYY-MM-DD or null. "
        "Only assign a due date that is explicitly stated in the note; do not invent tasks or dates. "
        "Return an empty array if there are no actionable tasks. Limit the result to 8 tasks."
    )
    raw = await _generate_voice_note_content(system_prompt, note["transcript"], max_tokens=1200)
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as error:
        raise HTTPException(status_code=502, detail="The AI provider returned invalid task suggestions.") from error

    suggestions = payload.get("tasks") if isinstance(payload, dict) else None
    if not isinstance(suggestions, list):
        raise HTTPException(status_code=502, detail="The AI provider returned invalid task suggestions.")

    validated: list[dict[str, Any]] = []
    for suggestion in suggestions[:8]:
        if not isinstance(suggestion, dict):
            raise HTTPException(status_code=502, detail="The AI provider returned an invalid task.")
        title = suggestion.get("title")
        subject = suggestion.get("subject", "General")
        priority = suggestion.get("priority", "medium")
        due_date = suggestion.get("due_date")
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 200:
            raise HTTPException(status_code=502, detail="The AI provider returned an invalid task title.")
        if not isinstance(subject, str) or not subject.strip():
            raise HTTPException(status_code=502, detail="The AI provider returned an invalid task subject.")
        if not isinstance(priority, str) or priority not in {"low", "medium", "high"}:
            raise HTTPException(status_code=502, detail="The AI provider returned an invalid task priority.")
        if due_date is not None:
            if not isinstance(due_date, str):
                raise HTTPException(status_code=502, detail="The AI provider returned an invalid task due date.")
            try:
                date.fromisoformat(due_date)
            except ValueError as error:
                raise HTTPException(status_code=502, detail="The AI provider returned an invalid task due date.") from error
        validated.append({
            "title": title.strip(),
            "subject": subject.strip(),
            "priority": priority,
            "due_date": due_date,
        })
    return validated


async def generate_voice_note_reviewer(note: dict[str, Any]) -> str:
    system_prompt = (
        "Create a clear study reviewer using only the supplied student voice note. "
        "Organize it with a title, key ideas, brief explanations, and a short self-test with answers. "
        "Do not invent facts; identify unclear or incomplete source details as such."
    )
    return await _generate_voice_note_content(system_prompt, note["transcript"], max_tokens=1800)


@app.get("/health")
def health():
    return {"status": "ok"}

@app.get("/settings/audio")
def read_audio_settings(request: Request):
    user = current_user(request)
    try:
        settings = get_audio_settings(user["id"])
    except ValueError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    return {
        **settings,
        "tts_voices": available_tts_voices(),
    }


@app.put("/settings/audio")
def update_audio_settings(req: AudioSettingsRequest, request: Request):
    user = current_user(request)
    updates = req.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=422, detail="At least one audio setting is required.")
    if any(value is None for value in updates.values()):
        raise HTTPException(status_code=422, detail="Audio settings cannot be null.")
    if "tts_rate" in updates and updates["tts_rate"] not in TTS_RATES:
        raise HTTPException(status_code=422, detail="Speech rate must be slow, normal, or fast.")
    selected_voice = next(
        (voice for voice in available_tts_voices() if voice["id"] == updates.get("tts_voice")),
        None,
    )
    if "tts_voice" in updates and selected_voice is None:
        raise HTTPException(status_code=422, detail="Select an available assistant voice.")
    if selected_voice and not selected_voice["available"]:
        raise HTTPException(
            status_code=503,
            detail="Configure AZURE_SPEECH_KEY and AZURE_SPEECH_REGION in backend/.env to enable Azure voices.",
        )
    try:
        settings = save_audio_settings(user["id"], updates)
    except ValueError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    return {key: settings[key] for key in updates}


def current_user(request: Optional[Request]) -> dict[str, Any]:
    if request is None:
        return {"id": "local-user", "email": None}
    authorization = request.headers.get("authorization", "")
    device_token = request.headers.get("x-device-token", "")
    configured_device_token = os.getenv("KASARITA_DEVICE_TOKEN", "")
    if device_token and configured_device_token and device_token == configured_device_token:
        if active_device_user:
            return active_device_user
    if authorization.lower().startswith("bearer "):
        token = authorization.split(" ", 1)[1].strip()
        session = chip_auth_sessions.get(token)
        if session and session["expires_at"] > time.time():
            return session["user"]
        if session:
            chip_auth_sessions.pop(token, None)
    if not os.getenv("SUPABASE_URL") or not os.getenv("SUPABASE_KEY"):
        return {"id": "local-user", "email": None}
    if not authorization.lower().startswith("bearer ") and os.getenv("KASARITA_REQUIRE_AUTH", "false").lower() != "true":
        return {"id": "local-user", "email": None}
    if not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="A Supabase access token is required.")
    token = authorization.split(" ", 1)[1].strip()
    try:
        response = httpx.get(
            f"{os.environ['SUPABASE_URL'].rstrip('/')}/auth/v1/user",
            headers={"apikey": os.environ["SUPABASE_KEY"], "Authorization": f"Bearer {token}"},
            timeout=10,
        )
        response.raise_for_status()
        user = response.json()
    except httpx.HTTPError as error:
        raise HTTPException(status_code=401, detail="Invalid or expired access token.") from error
    return {"id": user["id"], "email": user.get("email")}


class ChipRequest(BaseModel):
    chip_uid: str = Field(min_length=4, max_length=32)


class ProgressRequest(BaseModel):
    progress: dict[str, Any]


@app.get("/progress")
def read_progress(request: Request):
    user = current_user(request)
    return {"progress": get_study_progress(user["id"])}


@app.put("/progress")
def write_progress(req: ProgressRequest, request: Request):
    user = current_user(request)
    return {"progress": save_study_progress(user["id"], req.progress)}


@app.post("/auth/chip/login/start")
def start_chip_login():
    challenge_id = secrets.token_urlsafe(24)
    chip_login_challenges[challenge_id] = {
        "expires_at": time.time() + 60,
        "user": None,
    }
    return {"challenge_id": challenge_id, "expires_in": 60}


@app.get("/auth/chip/login/status/{challenge_id}")
def chip_login_status(challenge_id: str):
    challenge = chip_login_challenges.get(challenge_id)
    if not challenge:
        raise HTTPException(status_code=404, detail="RFID login challenge not found.")
    if challenge["expires_at"] <= time.time():
        chip_login_challenges.pop(challenge_id, None)
        raise HTTPException(status_code=410, detail="RFID login challenge expired.")
    if not challenge["user"]:
        return {"status": "pending"}

    token = secrets.token_urlsafe(32)
    chip_auth_sessions[token] = {
        "user": challenge["user"],
        "expires_at": time.time() + 3600,
    }
    chip_login_challenges.pop(challenge_id, None)
    return {"status": "authenticated", "access_token": token, "user": challenge["user"]}


@app.post("/auth/chip/enroll")
def enroll_user_chip(req: ChipRequest, request: Request):
    user = current_user(request)
    try:
        return {"status": "ok", "chip": enroll_chip(user["id"], req.chip_uid)}
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.post("/auth/chip/verify")
def verify_user_chip(req: ChipRequest):
    global active_device_user
    try:
        user_id = verify_chip(req.chip_uid)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    if not user_id:
        raise HTTPException(status_code=401, detail="Chip is not enrolled.")
    user = {"id": user_id, "email": None, "name": None}
    if os.getenv("SUPABASE_URL") and os.getenv("SUPABASE_KEY"):
        try:
            profile_response = httpx.get(
                f"{os.environ['SUPABASE_URL'].rstrip('/')}/auth/v1/admin/users/{user_id}",
                headers={
                    "apikey": os.environ["SUPABASE_KEY"],
                    "Authorization": f"Bearer {os.environ['SUPABASE_KEY']}",
                },
                timeout=10,
            )
            profile_response.raise_for_status()
            profile = profile_response.json()
            metadata = profile.get("user_metadata") or {}
            user["email"] = profile.get("email")
            user["name"] = metadata.get("full_name")
        except httpx.HTTPError:
            logger.warning("Could not load Supabase profile for RFID user %s.", user_id)
    for challenge in chip_login_challenges.values():
        if challenge["expires_at"] > time.time() and challenge["user"] is None:
            challenge["user"] = user
            break
    device_token = secrets.token_urlsafe(32)
    chip_auth_sessions[device_token] = {
        "user": user,
        "expires_at": time.time() + 3600,
    }
    active_device_user = user
    return {"status": "ok", "user_id": user_id, "access_token": device_token}

@app.post("/tts")
async def text_to_speech(req: TTSRequest, request: Request):
    text = clean_for_speech(req.text)
    if not text:
        raise HTTPException(status_code=422, detail="Text must contain speakable content.")

    authorization = request.headers.get("authorization", "")
    device_token = request.headers.get("x-device-token", "")
    configured_device_token = os.getenv("KASARITA_DEVICE_TOKEN", "")
    has_device_user = (
        device_token
        and configured_device_token
        and device_token == configured_device_token
        and active_device_user is not None
    )
    has_authorization = authorization.lower().startswith("bearer ")
    if (
        not has_authorization
        and not has_device_user
        and os.getenv("SUPABASE_URL")
        and os.getenv("SUPABASE_KEY")
    ):
        raise HTTPException(
            status_code=401,
            detail="Authenticate the ESP32 with an enrolled RFID card to use that account's audio settings.",
        )
    user_id = (
        current_user(request)["id"]
        if has_authorization or has_device_user
        else "local-user"
    )
    device_id = request.headers.get("x-device-id") or "unknown"
    started_at = time.perf_counter()
    logger.info("TTS started: device=%s", device_id)
    try:
        settings = get_audio_settings(user_id)
        synthesis_args = [
            text,
            settings["tts_voice"],
            settings.get("tts_rate", DEFAULT_TTS_RATE),
        ]
        pcm_audio = await run_in_threadpool(
            synthesize_speech_pcm,
            *synthesis_args,
        )
        pcm_audio = apply_speaker_volume(pcm_audio, settings["speaker_volume"])
    except TTSNotConfiguredError as error:
        logger.warning(
            "TTS unavailable: device=%s elapsed=%.2fs",
            device_id,
            time.perf_counter() - started_at,
        )
        raise HTTPException(status_code=503, detail=str(error)) from error
    except ValueError as error:
        logger.warning(
            "TTS failed: device=%s elapsed=%.2fs",
            device_id,
            time.perf_counter() - started_at,
        )
        raise HTTPException(status_code=503, detail=str(error)) from error
    except Exception as error:
        logger.exception(
            "TTS failed: device=%s elapsed=%.2fs",
            device_id,
            time.perf_counter() - started_at,
        )
        raise HTTPException(status_code=500, detail="Speech synthesis failed; check backend logs.") from error

    logger.info(
        "TTS completed: device=%s elapsed=%.2fs pcm_bytes=%d",
        device_id,
        time.perf_counter() - started_at,
        len(pcm_audio),
    )
    return Response(
        content=pcm_audio,
        media_type="audio/pcm",
        headers={"X-Audio-Sample-Rate": str(TTS_SAMPLE_RATE)},
    )

@app.post("/chat", response_model=ChatResponse)
async def chat(req: ChatRequest, request: Request):
    if req.device_id == "esp32-s3" and req.text.strip().casefold() == "boot":
        return ChatResponse(
            reply="Backend connected.",
            status="ok",
            intent="health_check",
            device_id=req.device_id,
        )

    user = current_user(request)
    source = "esp32" if (req.device_id and "esp" in req.device_id.lower()) else "web"
    session_id = req.session_id or req.device_id or "default"

    async def broadcast_chat_update(payload: dict[str, Any]) -> None:
        if request is None or source == "esp32":
            await manager.broadcast(payload)

    # Check if this text is a task or schedule command
    command = interpret_command(req.text)
    if command is not None:
        tool_name, arguments = command
        try:
            result = call_tool(tool_name, arguments, user["id"])
            if tool_name == "create_task":
                title = arguments.get("title", "task")
                due = format_calendar_date(result.get("due_date"))
                reply_text = f"I added the task {title}." if not due else f"I added the task {title} due {due}."
            elif tool_name == "complete_task":
                reply_text = "I marked that task as completed."
            elif tool_name == "delete_task":
                reply_text = "I removed that task for you."
            elif tool_name == "complete_reminder":
                reply_text = "I marked that reminder as done."
            elif tool_name == "delete_reminder":
                reply_text = "I deleted that reminder."
            elif tool_name == "create_reminder":
                title = arguments.get("title", "reminder")
                remind_at = format_calendar_date(result.get("remind_at"))
                reply_text = f"I created a reminder for {title}." if not remind_at else f"I created a reminder for {title} on {remind_at}."
            elif tool_name in ("get_tasks", "get_schedule"):
                if isinstance(result, list) and len(result) > 0:
                    titles = [item.get("title", "task") for item in result[:3]]
                    reply_text = f"You have {len(result)} items: {', '.join(titles)}."
                else:
                    reply_text = "You do not have any saved items right now."
            else:
                reply_text = result.get("title", "Done") if isinstance(result, dict) else "Done"

            reply_text = clean_for_speech(reply_text) or reply_text
            add_memory_message(session_id, "user", req.text)
            add_memory_message(session_id, "assistant", reply_text)

            await broadcast_chat_update({
                "reply": reply_text,
                "transcript": req.text,
                "status": "action_completed",
                "tool": tool_name,
                "source": source,
                "device_id": req.device_id,
            })
            return ChatResponse(reply=reply_text, status="ok", intent="command", device_id=req.device_id)
        except (TypeError, ValueError, sqlite3.Error) as error:
            logger.warning("Task/reminder command failed for %s: %s", tool_name, error)
            reply_text = "I couldn't save that task or reminder. Please try again."
            await broadcast_chat_update({
                "reply": reply_text,
                "transcript": req.text,
                "status": "error",
                "tool": tool_name,
                "source": source,
                "device_id": req.device_id,
            })
            return ChatResponse(reply=reply_text, status="error", intent="command", device_id=req.device_id)

    intent, fallback_reply = generate_reply(req.text)
    if intent in ("reminder", "timer", "study"):
        await broadcast_chat_update({
            "reply": fallback_reply,
            "transcript": req.text,
            "status": "ok",
            "source": source,
            "device_id": req.device_id,
        })
        return ChatResponse(reply=fallback_reply, status="ok", intent=intent, device_id=req.device_id)

    ai_status, reply = await _invoke_ai_tutor(req.text, session_id=user["id"], user_id=user["id"])
    if ai_status == "answered":
        await broadcast_chat_update({
            "reply": reply,
            "transcript": req.text,
            "status": "answered",
            "source": source,
            "device_id": req.device_id,
        })
        return ChatResponse(reply=reply, status="ok", intent=intent, device_id=req.device_id)
    if ai_status == "rate_limited":
        await broadcast_chat_update({
            "reply": reply,
            "transcript": req.text,
            "status": "rate_limited",
            "source": source,
            "device_id": req.device_id,
        })
        return ChatResponse(reply=reply, status="rate_limited", intent=intent, device_id=req.device_id)

    await broadcast_chat_update({
        "reply": fallback_reply,
        "transcript": req.text,
        "status": "ok",
        "source": source,
        "device_id": req.device_id,
    })
    return ChatResponse(reply=fallback_reply, status="ok", intent=intent, device_id=req.device_id)

@app.post("/ask", response_model=AskResponse)
async def ask(req: AskRequest, request: Request):
    user = current_user(request)
    question = req.question.strip()
    if not question:
        return AskResponse(
            status="error",
            answer="Please ask a question.",
            device_id=req.device_id,
        )

    session_id = user["id"]
    status, answer = await _invoke_ai_tutor(question, session_id=session_id, user_id=user["id"])
    return AskResponse(status=status, answer=answer, device_id=req.device_id)



async def ask_ai_tutor(question: str, session_id: str = "default", user_id: Optional[str] = None) -> tuple[str, str]:
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        return "not_configured", "AI tutoring is not configured yet. Set OPENAI_API_KEY in the backend environment."

    base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    model = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

    # Retrieve recent conversation memory
    history = get_memory_messages(session_id, limit=8, user_id=user_id)
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    for msg in history:
        messages.append({"role": msg["role"], "content": msg["content"]})
    messages.append({"role": "user", "content": question})

    payload = {
        "model": model,
        "messages": messages,
        "temperature": 0.4,
        "max_tokens": 512,
    }

    try:
        async with httpx.AsyncClient(timeout=45) as client:
            response = await client.post(
                f"{base_url}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json=payload,
            )
        response.raise_for_status()
        choice = response.json()["choices"][0]
        if choice.get("finish_reason") == "length":
            logger.warning("AI answer was truncated; retrying with a larger token limit.")
            choice = await request_ai_completion(base_url, payload)
        raw_answer = choice["message"]["content"].strip()
        answer = ensure_terminal_punctuation(clean_for_speech(raw_answer) or raw_answer)
    except httpx.HTTPStatusError as error:
        if error.response.status_code == 429:
            return (
                "rate_limited",
                "The AI tutor is temporarily unavailable because the provider limit was reached. "
                "Please check the API account quota or try again later.",
            )
        return "error", f"The AI provider returned HTTP {error.response.status_code}."
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as error:
        return "error", f"I could not reach the AI tutor: {error}"

    # Store turn into memory
    add_memory_message(session_id, "user", question, user_id=user_id)
    add_memory_message(session_id, "assistant", answer, user_id=user_id)

    return "answered", answer


async def ai_route_and_execute(transcript: str, bytes_received: int, device_id: Optional[str]) -> Optional[AudioResponse]:
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        return None

    session_id = device_id or "esp32"
    base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    model = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

    history = get_memory_messages(session_id, limit=6)
    messages = [
        {
            "role": "system",
            "content": (
                SYSTEM_PROMPT
                + " Always call a tool if the user wants to create, list, complete, or delete tasks or reminders. "
                "For questions, respond in brief conversational spoken English."
            ),
        }
    ]
    for msg in history:
        messages.append({"role": msg["role"], "content": msg["content"]})
    messages.append({"role": "user", "content": transcript})

    payload = {
        "model": model,
        "messages": messages,
        "tools": OPENAI_TOOL_DEFINITIONS,
        "tool_choice": "auto",
        "temperature": 0.2,
        "max_tokens": 512,
    }

    try:
        async with httpx.AsyncClient(timeout=45) as client:
            response = await client.post(
                f"{base_url}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json=payload,
            )
        if response.status_code != 200:
            return None

        response_choice = response.json()["choices"][0]
        if response_choice.get("finish_reason") == "length":
            logger.warning("AI voice response was truncated; retrying with a larger token limit.")
            response_choice = await request_ai_completion(base_url, payload)
        choice = response_choice["message"]
        tool_calls = choice.get("tool_calls")
        if tool_calls:
            call_info = tool_calls[0]["function"]
            tool_name = call_info["name"]
            arguments_str = call_info.get("arguments", "{}")
            arguments = json.loads(arguments_str) if isinstance(arguments_str, str) else arguments_str
            result = call_tool(tool_name, arguments, user["id"])
            action = {"tool": tool_name, "result": result}
            if tool_name == "create_task":
                title = arguments.get("title", "task")
                due = format_calendar_date(result.get("due_date"))
                answer_text = f"I added the task {title}." if not due else f"I added the task {title} due {due}."
            elif tool_name == "complete_task":
                answer_text = "I marked that task as completed."
            elif tool_name == "delete_task":
                answer_text = "I removed that task for you."
            elif tool_name == "complete_reminder":
                answer_text = "I marked that reminder as done."
            elif tool_name == "delete_reminder":
                answer_text = "I deleted that reminder."
            elif tool_name == "create_reminder":
                title = arguments.get("title", "reminder")
                remind_at = format_calendar_date(result.get("remind_at"))
                answer_text = f"I created a reminder for {title}." if not remind_at else f"I created a reminder for {title} on {remind_at}."
            elif tool_name in ("get_tasks", "get_schedule"):
                if isinstance(result, list) and len(result) > 0:
                    titles = [item.get("title", "task") for item in result[:3]]
                    answer_text = f"You have {len(result)} items: {', '.join(titles)}."
                else:
                    answer_text = "You do not have any saved items right now."
            else:
                answer_text = "Done."

            add_memory_message(session_id, "user", transcript)
            add_memory_message(session_id, "assistant", answer_text)

            return AudioResponse(
                status="action_completed",
                message=f"Completed {tool_name.replace('_', ' ')}.",
                bytes_received=bytes_received,
                transcript=transcript,
                answer=answer_text,
                action=action,
                device_id=device_id,
            )

        content = choice.get("content")
        if content:
            clean_answer = ensure_terminal_punctuation(clean_for_speech(content.strip()) or content.strip())
            add_memory_message(session_id, "user", transcript)
            add_memory_message(session_id, "assistant", clean_answer)
            return AudioResponse(
                status="answered",
                message="Speech recognized and answered.",
                bytes_received=bytes_received,
                transcript=transcript,
                answer=clean_answer,
                device_id=device_id,
            )
    except Exception:
        return None

    return None


@app.get("/mcp/tools")
def list_mcp_tools():
    return {"tools": TOOL_DEFINITIONS}

@app.post("/mcp/call")
def call_mcp_tool(req: ToolCallRequest, request: Request):
    user = current_user(request)
    try:
        result = call_tool(req.name, req.arguments, user["id"])
    except (TypeError, ValueError) as error:
        return {"status": "error", "tool": req.name, "error": str(error)}
    return {"status": "ok", "tool": req.name, "result": result}

@app.get("/tasks")
def list_tasks(request: Request):
    user = current_user(request)
    return {"tasks": get_tasks(user["id"])}

@app.get("/reminders")
def list_reminders(request: Request):
    user = current_user(request)
    return {"reminders": get_schedule(user["id"])}

@app.post("/reminders")
def create_reminder_endpoint(req: ReminderRequest, request: Request):
    user = current_user(request)
    try:
        result = call_tool(
            "create_reminder",
            {"title": req.title, "remind_at": req.remind_at},
            user["id"],
        )
    except (TypeError, ValueError, sqlite3.Error) as error:
        return {"status": "error", "error": str(error)}
    return {"status": "ok", "reminder": result}

@app.patch("/reminders/{reminder_id}")
def mark_reminder_done(reminder_id: str, request: Request):
    user = current_user(request)
    try:
        result = call_tool("complete_reminder", {"reminder_id": reminder_id}, user["id"])
    except (TypeError, ValueError) as error:
        return {"status": "error", "error": str(error)}
    return {"status": "ok", "reminder": result}

@app.delete("/reminders/{reminder_id}")
def remove_reminder(reminder_id: str, request: Request):
    user = current_user(request)
    try:
        call_tool("delete_reminder", {"reminder_id": reminder_id}, user["id"])
    except (TypeError, ValueError) as error:
        return {"status": "error", "error": str(error)}
    return {"status": "ok", "reminder_id": reminder_id}

@app.post("/tasks")
def create_task_endpoint(req: TaskRequest, request: Request):
    user = current_user(request)
    try:
        result = call_tool("create_task", req.arguments, user["id"])
    except (TypeError, ValueError) as error:
        return {"status": "error", "error": str(error)}
    return {"status": "ok", "task": result}

@app.patch("/tasks/{task_id}")
def update_task_endpoint(task_id: str, req: TaskRequest, request: Request):
    user = current_user(request)
    try:
        result = call_tool("update_task", {"task_id": task_id, "fields": req.arguments}, user["id"])
    except (TypeError, ValueError) as error:
        return {"status": "error", "error": str(error)}
    return {"status": "ok", "task": result}

@app.delete("/tasks/{task_id}")
def delete_task_endpoint(task_id: str, request: Request):
    user = current_user(request)
    try:
        call_tool("delete_task", {"task_id": task_id}, user["id"])
    except (TypeError, ValueError) as error:
        return {"status": "error", "error": str(error)}
    return {"status": "ok", "task_id": task_id}

@app.get("/voice-notes")
def list_voice_notes_endpoint(request: Request):
    user = current_user(request)
    try:
        return {"notes": get_voice_notes(user["id"])}
    except ValueError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error

@app.delete("/voice-notes/{note_id}")
def delete_voice_note_endpoint(note_id: str, request: Request):
    user = current_user(request)
    try:
        deleted = delete_voice_note(user["id"], note_id)
    except ValueError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    if not deleted:
        raise HTTPException(status_code=404, detail="Voice note not found.")
    return {"status": "ok", "note_id": note_id}

@app.post("/voice-notes/{note_id}/tasks")
async def suggest_voice_note_tasks_endpoint(note_id: str, request: Request):
    user = current_user(request)
    note = _voice_note_for_user(user["id"], note_id)
    tasks = await generate_voice_note_task_suggestions(note)
    return {"tasks": tasks}

@app.post("/voice-notes/{note_id}/reviewer")
async def generate_voice_note_reviewer_endpoint(note_id: str, request: Request):
    user = current_user(request)
    note = _voice_note_for_user(user["id"], note_id)
    reviewer = await generate_voice_note_reviewer(note)
    return {"reviewer": reviewer}

@app.post("/audio", response_model=AudioResponse)
async def audio(request: Request):
    user = current_user(request)
    device_id = request.headers.get("x-device-id") or "unknown"
    content_type = request.headers.get("content-type", "")
    if content_type.split(";", 1)[0].lower() != "audio/pcm":
        return AudioResponse(
            status="error",
            message="Expected audio/pcm audio data.",
            bytes_received=0,
            device_id=device_id,
        )

    logger.info("Audio upload started: device=%s", device_id)
    audio_bytes = await request.body()
    if not audio_bytes or len(audio_bytes) % 2:
        return AudioResponse(
            status="error",
            message="Audio must contain non-empty 16-bit PCM samples.",
            bytes_received=len(audio_bytes),
            device_id=device_id,
        )

    started_at = time.perf_counter()
    logger.info("STT started: device=%s bytes=%d", device_id, len(audio_bytes))
    try:
        transcript = await run_in_threadpool(transcribe_pcm, audio_bytes)
    except Exception as error:
        logger.exception(
            "STT failed: device=%s elapsed=%.2fs",
            device_id,
            time.perf_counter() - started_at,
        )
        return AudioResponse(
            status="error",
            message=f"Speech recognition failed: {error}",
            bytes_received=len(audio_bytes),
            device_id=device_id,
        )
    stt_result = (
        "unavailable" if transcript is None
        else "no speech" if not transcript
        else "transcript ready"
    )
    logger.info(
        "STT completed: device=%s elapsed=%.2fs result=%s",
        device_id,
        time.perf_counter() - started_at,
        stt_result,
    )
    if transcript is None:
        return AudioResponse(
            status="accepted",
            message="Audio received; speech recognition is not configured.",
            bytes_received=len(audio_bytes),
            device_id=device_id,
        )

    if not transcript:
        return AudioResponse(
            status="transcribed",
            message="No speech was detected.",
            bytes_received=len(audio_bytes),
            transcript="",
            device_id=device_id,
        )

    event_id = secrets.token_urlsafe(12)
    is_voice_note_request, note_text = _parse_voice_note_request(transcript)
    if is_voice_note_request:
        if not note_text:
            return AudioResponse(
                status="error",
                message="Please say what you want to save after the voice-note phrase.",
                bytes_received=len(audio_bytes),
                transcript=transcript,
                answer="Please say what to save after, save this as a voice note.",
                device_id=request.headers.get("x-device-id"),
            )
        try:
            note = save_voice_note(user["id"], note_text)
        except (ValueError, sqlite3.Error) as error:
            logger.warning("Could not save an ESP32 voice note for user %s: %s", user["id"], error)
            return AudioResponse(
                status="error",
                message=f"Could not save the voice note: {error}",
                bytes_received=len(audio_bytes),
                transcript=note_text,
                answer="I couldn't save that voice note. Please try again.",
                device_id=request.headers.get("x-device-id"),
            )
        return AudioResponse(
            status="note_saved",
            message="Voice note saved.",
            bytes_received=len(audio_bytes),
            transcript=note_text,
            answer="I saved that voice note. You can open Voice Notes in the web app.",
            action={"type": "save_voice_note", "note_id": note["id"]},
            device_id=request.headers.get("x-device-id"),
        )

    command = interpret_command(transcript)
    if command is not None:
        tool_name, arguments = command
        try:
            result = call_tool(tool_name, arguments, user["id"])
        except (TypeError, ValueError) as error:
            return AudioResponse(
                status="error",
                message=str(error),
                bytes_received=len(audio_bytes),
                transcript=transcript,
                device_id=request.headers.get("x-device-id"),
            )
        action = {"tool": tool_name, "result": result}
        if tool_name == "create_task":
            title = arguments.get("title", "task")
            due = format_calendar_date(result.get("due_date"))
            reply_text = f"I added the task {title}." if not due else f"I added the task {title} due {due}."
        elif tool_name == "complete_task":
            reply_text = "I marked that task as completed."
        elif tool_name == "delete_task":
            reply_text = "I removed that task for you."
        elif tool_name == "complete_reminder":
            reply_text = "I marked that reminder as done."
        elif tool_name == "delete_reminder":
            reply_text = "I deleted that reminder."
        elif tool_name == "create_reminder":
            title = arguments.get("title", "reminder")
            remind_at = format_calendar_date(result.get("remind_at"))
            reply_text = f"I created a reminder for {title}." if not remind_at else f"I created a reminder for {title} on {remind_at}."
        elif tool_name in ("get_tasks", "get_schedule"):
            if isinstance(result, list) and len(result) > 0:
                titles = [item.get("title", "task") for item in result[:3]]
                reply_text = f"You have {len(result)} items: {', '.join(titles)}."
            else:
                reply_text = "You do not have any saved items right now."
        else:
            reply_text = action["result"].get("title", "Done") if isinstance(action["result"], dict) else "Done"

        reply_text = clean_for_speech(reply_text) or reply_text
        session_id = user["id"]
        add_memory_message(session_id, "user", transcript)
        add_memory_message(session_id, "assistant", reply_text)

        resp = AudioResponse(
            status="action_completed",
            message=f"Completed {tool_name.replace('_', ' ')}.",
            bytes_received=len(audio_bytes),
            transcript=transcript,
            answer=reply_text,
            action=action,
            device_id=request.headers.get("x-device-id"),
        )
        await manager.broadcast({
            "event_id": event_id,
            "reply": reply_text,
            "transcript": transcript,
            "status": "action_completed",
            "tool": tool_name,
            "source": "esp32",
            "device_id": request.headers.get("x-device-id"),
        })
        return resp

    ai_result = await ai_route_and_execute(transcript, len(audio_bytes), user["id"])
    if ai_result is not None:
        broadcast_answer = ai_result.answer or ai_result.message
        await manager.broadcast({
            "event_id": event_id,
            "reply": broadcast_answer,
            "transcript": transcript,
            "status": ai_result.status,
            "source": "esp32",
            "device_id": ai_result.device_id,
        })
        return ai_result

    session_id = user["id"]
    ai_status, answer = await _invoke_ai_tutor(transcript, session_id=session_id, user_id=user["id"])
    resp = AudioResponse(
        status=ai_status,
        message="Speech recognized and answered." if ai_status == "answered" else answer,
        bytes_received=len(audio_bytes),
        transcript=transcript,
        answer=answer,
        device_id=request.headers.get("x-device-id"),
    )
    await manager.broadcast({
        "event_id": event_id,
        "reply": answer,
        "transcript": transcript,
        "status": ai_status,
        "source": "esp32",
        "device_id": request.headers.get("x-device-id"),
    })
    return resp


def piper_models_directory() -> Path:
    return Path(__file__).resolve().parents[1] / "models"


AZURE_TTS_VOICES = (
    ("azure:en-US-AriaNeural", "Azure Aria (online)", "en-US-AriaNeural"),
    ("azure:en-US-JennyNeural", "Azure Jenny (online)", "en-US-JennyNeural"),
    ("azure:en-US-GuyNeural", "Azure Guy (online)", "en-US-GuyNeural"),
)

AZURE_SPEECH_RATES = {
    "slow": "-20%",
    "normal": "+0%",
    "fast": "+20%",
}


def available_tts_voices() -> list[dict[str, Any]]:
    voices = []
    for model_path in sorted(piper_models_directory().glob("*.onnx")):
        voice_name = model_path.stem.removeprefix("en_US-").rsplit("-", 1)[0]
        label = voice_name.replace("_", " ").title().replace("Hfc", "HFC")
        voices.append({"id": model_path.name, "label": f"{label} (offline)", "available": True})
    voices.extend(
        {
            "id": voice_id,
            "label": label,
            "available": azure_speech_is_configured(),
        }
        for voice_id, label, _ in AZURE_TTS_VOICES
    )
    return voices


@lru_cache(maxsize=3)
def get_piper_voice(voice_name: Optional[str] = None):
    if voice_name is None:
        model_path = Path(os.getenv("PIPER_MODEL", "models/en_US-hfc_female-medium.onnx"))
        if not model_path.is_absolute():
            model_path = Path(__file__).resolve().parents[1] / model_path
    else:
        if Path(voice_name).name != voice_name or not voice_name.endswith(".onnx"):
            raise TTSNotConfiguredError("Select an available Piper voice.")
        model_path = piper_models_directory() / voice_name
    if not model_path.is_file():
        raise TTSNotConfiguredError(
            f"Piper voice model not found at {model_path}. Install a Piper voice model "
            "or select an installed voice in Settings."
        )

    try:
        from piper import PiperVoice
    except ImportError as error:
        raise TTSNotConfiguredError(
            "Piper is not installed. Install backend requirements to enable ESP32 speech."
        ) from error

    try:
        return PiperVoice.load(str(model_path))
    except Exception as error:
        logger.exception("Could not load Piper model at %s.", model_path)
        raise TTSNotConfiguredError(f"Could not load Piper voice model at {model_path}.") from error


def synthesize_azure_speech_pcm(
    text: str,
    voice_id: str,
    speech_rate: str = DEFAULT_TTS_RATE,
) -> bytes:
    voice_name = next(
        (name for configured_id, _, name in AZURE_TTS_VOICES if configured_id == voice_id),
        None,
    )
    if voice_name is None:
        raise TTSNotConfiguredError("Select an available Azure voice.")
    if speech_rate not in AZURE_SPEECH_RATES:
        raise ValueError("Speech rate must be slow, normal, or fast.")
    api_key = os.getenv("AZURE_SPEECH_KEY", "").strip()
    region = os.getenv("AZURE_SPEECH_REGION", "").strip().lower()
    if not api_key or not region or not re.fullmatch(r"[a-z0-9-]+", region):
        raise TTSNotConfiguredError(
            "Azure voices require AZURE_SPEECH_KEY and AZURE_SPEECH_REGION in backend/.env."
        )

    ssml = (
        "<speak version='1.0' xml:lang='en-US'>"
        f"<voice name='{voice_name}'>"
        f"<prosody rate='{AZURE_SPEECH_RATES[speech_rate]}'>{escape(text)}</prosody>"
        "</voice>"
        "</speak>"
    )
    try:
        response = httpx.post(
            f"https://{region}.tts.speech.microsoft.com/cognitiveservices/v1",
            content=ssml.encode("utf-8"),
            headers={
                "Ocp-Apim-Subscription-Key": api_key,
                "Content-Type": "application/ssml+xml",
                "X-Microsoft-OutputFormat": "raw-16khz-16bit-mono-pcm",
                "User-Agent": "Kasarita",
            },
            timeout=45,
        )
        response.raise_for_status()
    except httpx.HTTPStatusError as error:
        raise RuntimeError(
            f"Azure AI Speech synthesis returned HTTP {error.response.status_code}. "
            "Check the key, region, and F0 quota."
        ) from error
    except httpx.HTTPError as error:
        raise RuntimeError("Could not reach Azure AI Speech for voice synthesis.") from error

    if not response.content or len(response.content) % 2:
        raise RuntimeError("Azure AI Speech returned invalid PCM audio.")
    return response.content


def synthesize_speech_pcm(
    text: str,
    voice_name: Optional[str] = None,
    speech_rate: str = DEFAULT_TTS_RATE,
) -> bytes:
    if speech_rate not in TTS_RATES:
        raise ValueError("Unsupported speech rate.")
    if voice_name and voice_name.startswith("azure:"):
        return synthesize_azure_speech_pcm(text, voice_name, speech_rate)
    voice = get_piper_voice(voice_name)
    if speech_rate == DEFAULT_TTS_RATE:
        chunks = list(voice.synthesize(text))
    else:
        from piper.config import SynthesisConfig

        chunks = list(
            voice.synthesize(
                text,
                syn_config=SynthesisConfig(
                    length_scale=PIPER_LENGTH_SCALES[speech_rate]
                ),
            )
        )
    if not chunks:
        raise RuntimeError("Piper returned no audio.")

    first = chunks[0]
    source_rate = first.sample_rate
    if first.sample_width != 2 or first.sample_channels != 1 or source_rate <= 0:
        raise RuntimeError("Piper voice must produce mono 16-bit PCM audio.")
    if any(
        chunk.sample_rate != source_rate
        or chunk.sample_width != 2
        or chunk.sample_channels != 1
        for chunk in chunks
    ):
        raise RuntimeError("Piper returned audio chunks with inconsistent formats.")

    samples = array("h")
    for chunk in chunks:
        samples.frombytes(chunk.audio_int16_bytes)
    if sys.byteorder != "little":
        samples.byteswap()

    if source_rate == TTS_SAMPLE_RATE:
        return samples.tobytes()

    output_count = round((len(samples) - 1) * TTS_SAMPLE_RATE / source_rate) + 1
    resampled = array("h")
    for index in range(output_count):
        source_position = index * source_rate / TTS_SAMPLE_RATE
        left = int(source_position)
        right = min(left + 1, len(samples) - 1)
        fraction = source_position - left
        sample = round(samples[left] + (samples[right] - samples[left]) * fraction)
        resampled.append(max(-32768, min(32767, sample)))

    if sys.byteorder != "little":
        resampled.byteswap()
    return resampled.tobytes()


@app.get("/memory")
def get_memory_endpoint(request: Request, session_id: str = "default", limit: int = 20):
    user = current_user(request)
    target_session = session_id if user["id"] == "local-user" else user["id"]
    return {"session_id": target_session, "messages": get_memory_messages(target_session, limit=limit, user_id=None if user["id"] == "local-user" else user["id"])}


@app.delete("/memory")
def clear_memory_endpoint(request: Request, session_id: str = "default"):
    user = current_user(request)
    target_session = session_id if user["id"] == "local-user" else user["id"]
    clear_memory(target_session, user_id=None if user["id"] == "local-user" else user["id"])
    return {"status": "ok", "message": f"Cleared memory for {target_session}"}


@lru_cache(maxsize=1)
def get_transcription_model():
    from faster_whisper import WhisperModel

    return WhisperModel(
        os.getenv("WHISPER_MODEL", "small.en"),
        device="cpu",
        compute_type="int8",
    )


def azure_speech_is_configured() -> bool:
    region = os.getenv("AZURE_SPEECH_REGION", "").strip().lower()
    return bool(os.getenv("AZURE_SPEECH_KEY", "").strip() and re.fullmatch(r"[a-z0-9-]+", region))


def pcm_to_wav(audio_bytes: bytes) -> io.BytesIO:
    wav_buffer = io.BytesIO()
    with wave.open(wav_buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(16000)
        wav_file.writeframes(audio_bytes)
    wav_buffer.seek(0)
    return wav_buffer


def transcribe_pcm(audio_bytes: bytes) -> Optional[str]:
    try:
        model = get_transcription_model()
    except ImportError:
        return None

    wav_buffer = pcm_to_wav(audio_bytes)
    segments, _ = model.transcribe(wav_buffer, beam_size=5, vad_filter=True)
    return " ".join(segment.text.strip() for segment in segments).strip()

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await manager.connect(websocket)
    try:
        while True:
            data = await websocket.receive_text()
            try:
                payload = json.loads(data)
            except json.JSONDecodeError:
                continue
            text = payload.get("text", "").strip()
            device_id = payload.get("device_id")
            session_id = payload.get("session_id") or device_id or "web"
            source = payload.get("source", "web")
            if not text:
                continue

            if interpret_command(text) is not None:
                await chat(ChatRequest(text=text, device_id=device_id, session_id=session_id), None)
                continue

            ai_status, reply = await _invoke_ai_tutor(text, session_id=session_id)
            if ai_status not in ("answered", "rate_limited"):
                _, reply = generate_reply(text)

            await websocket.send_text(json.dumps({
                "reply": reply,
                "transcript": text,
                "status": ai_status,
                "source": source,
                "device_id": device_id,
            }))
    except WebSocketDisconnect:
        manager.disconnect(websocket)


def generate_reply(text: str) -> tuple[str, str]:
    text = (text or "").strip()
    lowered = text.lower()
    if not text:
        return "idle", "I didn't catch any speech. Please try again."

    if "reminder" in lowered:
        return "reminder", "I can help you create a reminder."
    if "timer" in lowered:
        return "timer", "I can start a timer for you."
    if "study" in lowered:
        return "study", "Great idea. I can log your study session."

    return "general", f"You said: {text}"
