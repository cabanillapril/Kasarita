import asyncio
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
from typing import Any, Awaitable, Callable, Optional
from dotenv import load_dotenv
from xml.sax.saxutils import escape
from . import mcp as mcp_module
from .mcp import (
    call_tool,
    get_tasks,
    create_task,
    get_study_stats,
    get_due_soon,
    get_schedule,
    list_subjects,
    resolve_task_candidates,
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
    refresh_gamification,
    create_subject,
    rename_subject,
    archive_subject,
    start_study_session,
    get_open_study_session,
    get_study_session_by_id,
    list_study_sessions,
    pause_study_session,
    resume_study_session,
    stop_study_session,
    cancel_study_session,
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
pending_task_deletions: dict[str, dict[str, Any]] = {}
pending_study_sessions: dict[str, dict[str, int]] = {}
pending_voice_notes: set[str] = set()
pending_http_voice_metrics: dict[str, dict[str, Any]] = {}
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
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is not configured.")

    async with httpx.AsyncClient(timeout=45) as client:
        for token_limit in (512, 768):
            request_payload = {**payload}
            request_payload.pop("max_tokens", None)
            request_payload["max_completion_tokens"] = token_limit
            response = await client.post(
                f"{base_url}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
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


async def request_ai_completion_stream(
    base_url: str,
    payload: dict[str, Any],
    on_text_delta: Callable[[str], Awaitable[None]],
) -> dict[str, Any]:
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is not configured.")

    request_payload = {**payload, "stream": True, "max_completion_tokens": 768}
    request_payload.pop("max_tokens", None)
    content_parts: list[str] = []
    tool_calls: dict[int, dict[str, Any]] = {}
    finish_reason = None

    async with httpx.AsyncClient(timeout=45) as client:
        async with client.stream(
            "POST",
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json=request_payload,
        ) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    event = json.loads(data)
                except json.JSONDecodeError as error:
                    raise RuntimeError("AI provider returned an invalid stream event.") from error

                choices = event.get("choices") or []
                if not choices:
                    continue
                choice = choices[0]
                delta = choice.get("delta") or {}
                text_delta = delta.get("content")
                if isinstance(text_delta, str) and text_delta:
                    content_parts.append(text_delta)
                    await on_text_delta(text_delta)

                for tool_delta in delta.get("tool_calls") or []:
                    index = tool_delta.get("index")
                    if not isinstance(index, int):
                        continue
                    tool_call = tool_calls.setdefault(
                        index,
                        {
                            "id": "",
                            "type": "function",
                            "function": {"name": "", "arguments": ""},
                        },
                    )
                    if tool_delta.get("id"):
                        tool_call["id"] += tool_delta["id"]
                    function_delta = tool_delta.get("function") or {}
                    tool_call["function"]["name"] += function_delta.get("name", "")
                    tool_call["function"]["arguments"] += function_delta.get("arguments", "")

                if choice.get("finish_reason") is not None:
                    finish_reason = choice["finish_reason"]

    if finish_reason is None:
        raise RuntimeError("AI provider closed the stream before completing the response.")
    return {
        "finish_reason": finish_reason,
        "message": {
            "content": "".join(content_parts),
            "tool_calls": [tool_calls[index] for index in sorted(tool_calls)],
        },
    }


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
        "max_completion_tokens": max_tokens,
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
        logger.warning(
            "Could not generate voice-note content (%s)",
            type(error).__name__,
        )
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
        r"^\s*(?:please\s+)?(?:"
        r"save\s+(?:(?:this|that)\s+as\s+)?(?:a\s+)?voice\s+note|"
        r"take\s+(?:a\s+)?voice\s+note|record\s+(?:a\s+)?voice\s+note"
        r")\b\s*[:,;-]?\s*(.*)$",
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
    progress = get_study_progress(user["id"]) or {}
    gamification = refresh_gamification(user["id"])
    public_progress = {
        key: value
        for key, value in progress.items()
        if key not in {
            "subjects",
            "subjectTime",
            "xp",
            "streak",
            "lastStudyDate",
            "achievements",
            "quests",
        } and not key.startswith("_")
    }
    public_progress.update(gamification)
    public_progress["weeklyStudyMinutes"] = get_study_stats(user["id"], "week")["total_minutes"]
    return {
        "progress": public_progress
    }


@app.put("/progress")
def write_progress(req: ProgressRequest, request: Request):
    user = current_user(request)
    return {"progress": save_study_progress(user["id"], req.progress)}


class SubjectRequest(BaseModel):
    name: str = Field(min_length=1, max_length=60)


class StudySessionStartRequest(BaseModel):
    subject_id: str = Field(min_length=1)
    duration_minutes: int = Field(default=25, ge=1, le=240)
    task_id: Optional[str] = None
    source: str = "web"


def raise_study_api_error(error: ValueError) -> None:
    known_status = getattr(error, "status_code", None)
    if known_status in {404, 409}:
        raise HTTPException(status_code=known_status, detail=str(error)) from error
    detail = str(error)
    status_code = 503 if "supabase" in detail.lower() or "could not reach" in detail.lower() else 422
    raise HTTPException(status_code=status_code, detail=detail) from error


def has_valid_device_token(request: Request) -> bool:
    provided = request.headers.get("x-device-token", "")
    configured = os.getenv("KASARITA_DEVICE_TOKEN", "")
    return bool(provided and configured and secrets.compare_digest(provided, configured))


def session_operation_user_id(request: Request, session_id: str) -> str:
    if has_valid_device_token(request):
        session = get_study_session_by_id(session_id)
        if session and session.get("source") == "device":
            return str(session["user_id"])
    return current_user(request)["id"]


@app.get("/subjects")
def read_subjects(request: Request, include_archived: bool = False):
    user = current_user(request)
    try:
        return {"subjects": list_subjects(user["id"], include_archived)}
    except ValueError as error:
        raise_study_api_error(error)


@app.post("/subjects", status_code=201)
def add_subject(req: SubjectRequest, request: Request):
    user = current_user(request)
    try:
        return {"subject": create_subject(user["id"], req.name)}
    except ValueError as error:
        raise_study_api_error(error)


@app.patch("/subjects/{subject_id}")
def update_subject(subject_id: str, req: SubjectRequest, request: Request):
    user = current_user(request)
    try:
        return {"subject": rename_subject(user["id"], subject_id, req.name)}
    except ValueError as error:
        raise_study_api_error(error)


@app.post("/subjects/{subject_id}/archive")
def remove_subject(subject_id: str, request: Request):
    user = current_user(request)
    try:
        return {"subject": archive_subject(user["id"], subject_id)}
    except ValueError as error:
        raise_study_api_error(error)


@app.get("/study-sessions")
def read_study_sessions(request: Request, limit: int = 100):
    user = current_user(request)
    return {"sessions": list_study_sessions(user["id"], limit)}


@app.get("/study-sessions/open")
def read_open_study_session(request: Request):
    if has_valid_device_token(request):
        return {"session": None}

    session = None
    user = current_user(request)
    session = get_open_study_session(user["id"])
    if session is None:
        return {"session": None}

    remaining_seconds = mcp_module.study_session_remaining_seconds(session)
    session = {
        **session,
        "remaining_seconds": remaining_seconds,
        "is_paused": bool(session.get("paused_at")),
    }
    return {"session": session}


@app.post("/study-sessions", status_code=201)
def add_study_session(req: StudySessionStartRequest, request: Request):
    user = current_user(request)
    try:
        session = start_study_session(
            user["id"],
            req.subject_id,
            req.duration_minutes,
            req.task_id,
            "device" if has_valid_device_token(request) else "web",
        )
        return {"session": session}
    except ValueError as error:
        raise_study_api_error(error)


@app.post("/study-sessions/{session_id}/pause")
def pause_study_session_endpoint(session_id: str, request: Request):
    try:
        owner_id = session_operation_user_id(request, session_id)
        return {"session": pause_study_session(owner_id, session_id)}
    except ValueError as error:
        raise_study_api_error(error)


@app.post("/study-sessions/{session_id}/resume")
def resume_study_session_endpoint(session_id: str, request: Request):
    try:
        owner_id = session_operation_user_id(request, session_id)
        return {"session": resume_study_session(owner_id, session_id)}
    except ValueError as error:
        raise_study_api_error(error)


@app.post("/study-sessions/{session_id}/stop")
def stop_study_session_endpoint(session_id: str, request: Request):
    try:
        owner_id = session_operation_user_id(request, session_id)
        return {"session": stop_study_session(owner_id, session_id)}
    except ValueError as error:
        raise_study_api_error(error)


@app.delete("/study-sessions/{session_id}")
def cancel_study_session_endpoint(session_id: str, request: Request):
    try:
        owner_id = session_operation_user_id(request, session_id)
        cancel_study_session(owner_id, session_id)
        return {"status": "ok", "session_id": session_id}
    except ValueError as error:
        raise_study_api_error(error)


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
    request_id = _request_id(request.headers.get("x-request-id"))
    started_at = time.perf_counter()
    text = clean_for_speech(req.text)
    if not text:
        logger.error("voice_request id=%s step=tts failed (empty_text)", request_id)
        _finish_http_voice_log(
            request_id,
            0,
            "error",
            started_at,
        )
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
        logger.error("voice_request id=%s step=authentication failed", request_id)
        _finish_http_voice_log(request_id, 0, "error", started_at)
        raise HTTPException(
            status_code=401,
            detail="Authenticate the ESP32 with an enrolled RFID card to use that account's audio settings.",
        )
    try:
        user_id = (
            current_user(request)["id"]
            if has_authorization or has_device_user
            else "local-user"
        )
    except HTTPException:
        logger.error("voice_request id=%s step=authentication failed", request_id)
        _finish_http_voice_log(request_id, 0, "error", started_at)
        raise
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
        elapsed_ms = round((time.perf_counter() - started_at) * 1000)
        logger.error(
            "voice_request id=%s step=tts failed (%s)",
            request_id,
            type(error).__name__,
        )
        _finish_http_voice_log(request_id, elapsed_ms, "error", started_at)
        raise HTTPException(status_code=503, detail=str(error)) from error
    except ValueError as error:
        elapsed_ms = round((time.perf_counter() - started_at) * 1000)
        logger.error(
            "voice_request id=%s step=tts failed (%s)",
            request_id,
            type(error).__name__,
        )
        _finish_http_voice_log(request_id, elapsed_ms, "error", started_at)
        raise HTTPException(status_code=503, detail=str(error)) from error
    except Exception as error:
        elapsed_ms = round((time.perf_counter() - started_at) * 1000)
        logger.error(
            "voice_request id=%s step=tts failed (%s)",
            request_id,
            type(error).__name__,
        )
        _finish_http_voice_log(request_id, elapsed_ms, "error", started_at)
        raise HTTPException(status_code=500, detail="Speech synthesis failed; check backend logs.") from error

    tts_ms = round((time.perf_counter() - started_at) * 1000)
    _finish_http_voice_log(request_id, tts_ms, "completed", started_at)
    return Response(
        content=pcm_audio,
        media_type="audio/pcm",
        headers={
            "X-Audio-Sample-Rate": str(TTS_SAMPLE_RATE),
            "X-Request-Id": request_id,
        },
    )

def _format_tool_result(tool_name: str, arguments: dict[str, Any], result: Any) -> str:
    if tool_name == "create_task":
        title = result["title"]
        due_date = format_calendar_date(result.get("due_date"))
        due_text = f" due {due_date}" if due_date else ""
        return f"I added {title}{due_text} under {result['subject']}."
    if tool_name == "complete_task":
        return "I marked that task as completed."
    if tool_name == "delete_task":
        return "I deleted that task."
    if tool_name == "save_voice_note":
        return "I saved that voice note. You can open Voice Notes in the web app."
    if tool_name == "get_voice_notes":
        if not result:
            return "You do not have any saved voice notes yet."
        notes = [
            str(note.get("transcript") or "").strip()[:300]
            for note in result
            if str(note.get("transcript") or "").strip()
        ]
        return "Your recent voice notes are: " + "; ".join(notes) + "."
    if tool_name == "get_top_priority_task":
        if not result:
            return "You have no incomplete tasks to prioritize."
        due_date = format_calendar_date(str(result.get("due_date") or "")[:10])
        due_text = f", due {due_date}" if due_date else ""
        subject_text = f" for {result['subject']}" if result.get("subject") else ""
        return (
            f"Your top priority is {result['title']}{subject_text}, "
            f"marked {result.get('priority', 'medium')} priority{due_text}."
        )
    if tool_name == "get_user_overview":
        stats = result["study_stats"]
        top_task = result["tasks"]["top_priority"]
        subjects = result["subjects"]
        achievements = result["unlocked_achievements"]
        quests = result["quests"]
        open_session = result["open_study_session"]
        top_task_text = (
            f" Your top priority task is {top_task['title']}."
            if top_task else " You have no incomplete tasks."
        )
        subject_text = (
            f" Your active subjects are {', '.join(subjects)}."
            if subjects else " You do not have any active subjects."
        )
        achievement_text = (
            f" You have unlocked {', '.join(achievements[:3])}."
            if achievements else " You have not unlocked any achievements yet."
        )
        quest_text = (
            " Your current quests are "
            + "; ".join(
                f"{quest['title']}: {quest['progress']} of {quest['target']}"
                for quest in quests[:3]
            )
            + "."
            if quests else ""
        )
        session_text = (
            f" Your {open_session['duration_minutes']}-minute study session for "
            f"{open_session['subject_name']} is currently open."
            if open_session else ""
        )
        return (
            f"You are Level {result['level']} with {result['xp']} XP and a "
            f"{result['streak']}-day study streak. You studied {stats['today']['total_minutes']} "
            f"minutes today and {stats['week']['total_minutes']} minutes this week. "
            f"You have {result['tasks']['active_count']} active tasks, "
            f"{result['pending_reminder_count']} pending reminders."
            + top_task_text
            + subject_text
            + achievement_text
            + quest_text
            + session_text
        )
    if tool_name == "create_reminder":
        remind_at = format_calendar_date(result.get("remind_at"))
        return f"I created a reminder for {result['title']}" + (f" on {remind_at}." if remind_at else ".")
    if tool_name == "complete_reminder":
        return "I marked that reminder as done."
    if tool_name == "delete_reminder":
        return "I deleted that reminder."
    if tool_name in {"get_tasks", "get_schedule"}:
        items = result if isinstance(result, list) else []
        if not items:
            return "You do not have any saved items right now."
        labels = [str(item.get("title", "Untitled")) for item in items[:5]]
        return f"You have {len(items)} saved items: {', '.join(labels)}."
    if tool_name == "search_tasks":
        if not result:
            filters = []
            if arguments.get("subject"):
                filters.append(f"for {arguments['subject']}")
            if arguments.get("due_date"):
                filters.append(f"due {format_calendar_date(arguments['due_date'])}")
            if arguments.get("overdue"):
                filters.append("that are overdue")
            if arguments.get("priority"):
                filters.append(f"with {arguments['priority']} priority")
            if arguments.get("status"):
                filters.append(f"with {arguments['status'].replace('_', ' ')} status")
            qualifier = " " + " ".join(filters) if filters else ""
            return f"I couldn't find any tasks{qualifier}."

        status_labels = {
            "pending": "to do",
            "to do": "to do",
            "in_progress": "in progress",
            "completed": "completed",
        }
        labels = []
        for task in result[:10]:
            details = [
                f"{task.get('priority', 'medium')} priority",
                status_labels.get(str(task.get("status", "pending")).casefold(), "to do"),
            ]
            if task.get("subject"):
                details.append(str(task["subject"]))
            if task.get("due_date"):
                details.append(f"due {format_calendar_date(str(task['due_date'])[:10])}")
            labels.append(f"{task.get('title', 'Untitled task')}, {', '.join(details)}")
        more = f" And {len(result) - len(labels)} more." if len(result) > len(labels) else ""
        return f"Found {len(result)} matching tasks: {'; '.join(labels)}.{more}"
    if tool_name == "list_subjects":
        names = [item["name"] for item in result]
        return f"Your active subjects are {', '.join(names)}." if names else "You do not have any active subjects."
    if tool_name == "get_due_soon":
        tasks = result["tasks"]
        if not tasks:
            return "You have no incomplete tasks due in the next week."
        labels = [
            f"{item['title']} due {format_calendar_date(str(item.get('due_date') or '')[:10])}"
            for item in tasks
        ]
        return "Tasks due soon: " + "; ".join(labels) + "."
    if tool_name == "get_study_stats":
        period_names = {"today": "today", "week": "this week", "all_time": "in total"}
        return (
            f"You studied {result['total_minutes']} minutes across "
            f"{result['session_count']} completed sessions {period_names[result['period']]}."
        )
    if tool_name == "start_study_session":
        return f"I started a {result['duration_minutes']}-minute study session for {result['subject_name']}."
    if tool_name == "pause_study_session":
        return f"I paused your study session for {result['subject_name']}."
    if tool_name == "resume_study_session":
        return f"I resumed your study session for {result['subject_name']}."
    if tool_name == "stop_study_session":
        return f"I stopped your study session after {result['minutes']} active minutes."
    return "Done."


def _confirmation_value(text: str) -> Optional[bool]:
    normalized = re.sub(r"[.,!?]+", " ", text.strip().casefold())
    normalized = " ".join(normalized.split()).strip()
    if re.fullmatch(
        r"(?:yes|yeah|yep|sure|confirm(?:ed)?|go ahead|do it|delete it|okay)"
        r"(?:\s+(?:please|delete it|go ahead))?",
        normalized,
    ):
        return True
    if re.fullmatch(
        r"(?:no|no thanks|cancel|never\s+mind|nevermind)"
        r"(?:\s+(?:please|keep it|cancel))?",
        normalized,
    ):
        return False
    return None


def _remember_turn(session_id: str, user_id: str, text: str, answer: str) -> None:
    if user_id == "local-user" and use_supabase():
        return
    try:
        add_memory_message(session_id, "user", text, user_id=user_id)
        add_memory_message(session_id, "assistant", answer, user_id=user_id)
    except Exception as error:
        logger.error(
            "Could not save conversation memory (%s)",
            type(error).__name__,
        )


def _make_tool_response(tool_name: str, arguments: dict[str, Any], result: Any) -> dict[str, Any]:
    reply = clean_for_speech(_format_tool_result(tool_name, arguments, result))
    return {
        "status": "action_completed",
        "answer": reply,
        "tool": tool_name,
        "action": {"tool": tool_name, "result": result},
    }


def _handle_tool_call(
    tool_name: str,
    arguments: dict[str, Any],
    user_id: str,
    source: str,
    confirm_delete: bool = False,
) -> dict[str, Any]:
    try:
        result = call_tool(
            tool_name,
            arguments,
            user_id,
            confirm_delete=confirm_delete,
            source=source,
            strict_subject=True,
        )
        return _make_tool_response(tool_name, arguments, result)
    except mcp_module.DeleteConfirmationRequired as error:
        pending_task_deletions[user_id] = {
            "mode": "confirm",
            "task_id": error.task["id"],
            "title": error.task.get("title", "this task"),
        }
        return {
            "status": "needs_confirmation",
            "answer": f"Are you sure you want to delete {error.task.get('title', 'this task')}? Please say yes or no.",
            "tool": tool_name,
        }
    except mcp_module.AmbiguousTaskError as error:
        if tool_name == "delete_task":
            pending_task_deletions[user_id] = {
                "mode": "choose",
                "search_term": arguments.get("task_id", ""),
                "task_ids": [task["id"] for task in error.candidates],
            }
        return {"status": "needs_clarification", "answer": str(error), "tool": tool_name}
    except (TypeError, ValueError, sqlite3.Error) as error:
        if isinstance(error, sqlite3.Error):
            logger.error(
                "Tool %s failed (%s)",
                tool_name,
                type(error).__name__,
            )
        else:
            logger.warning(
                "Tool %s rejected arguments (%s)",
                tool_name,
                type(error).__name__,
            )
        if tool_name in {"create_task", "create_reminder"} and "storage" in str(error).casefold():
            answer = f"I couldn't save that task or reminder: {error}"
        else:
            answer = str(error)
        return {"status": "error", "answer": answer, "tool": tool_name}


def _study_subject_clarification(user_id: str, duration_minutes: int) -> dict[str, str]:
    subjects = list_subjects(user_id)
    if not subjects:
        answer = "There are no active subjects. Add a subject before starting a study session."
    else:
        choices = ", ".join(subject["name"] for subject in subjects)
        answer = (
            f"Which subject should I use for your {duration_minutes}-minute session? "
            f"Choose from: {choices}."
        )
    return {
        "status": "needs_clarification",
        "answer": answer,
        "tool": "start_study_session",
    }


async def route_conversation_message(
    text: str,
    user_id: str,
    session_id: str,
    source: str = "web",
    on_ai_text: Optional[Callable[[str], Awaitable[None]]] = None,
    timings: Optional[dict[str, int]] = None,
) -> dict[str, Any]:
    pending = pending_task_deletions.get(user_id)
    if pending and pending.get("mode") == "confirm":
        confirmation = _confirmation_value(text)
        if confirmation is not None:
            pending_task_deletions.pop(user_id, None)
            if not confirmation:
                return {"status": "cancelled", "answer": "Okay, I kept the task."}
            response = _handle_tool_call(
                "delete_task",
                {"task_id": pending["task_id"]},
                user_id,
                source,
                confirm_delete=True,
            )
            return response
        pending_task_deletions.pop(user_id, None)
    elif pending and pending.get("mode") == "target":
        normalized = text.strip().casefold().strip(".,!? ")
        if normalized in {"cancel", "never mind", "nevermind", "no"}:
            pending_task_deletions.pop(user_id, None)
            return {"status": "cancelled", "answer": "Okay, I won't delete a task."}
        explicit_target = mcp_module.parse_task_delete_request(text)
        search_term = explicit_target or text.strip()
        candidates = resolve_task_candidates(search_term, user_id)
        if len(candidates) == 1:
            pending_task_deletions[user_id] = {
                "mode": "confirm",
                "task_id": candidates[0]["id"],
                "title": candidates[0].get("title", "this task"),
            }
            return {
                "status": "needs_confirmation",
                "answer": f"Are you sure you want to delete {candidates[0].get('title', 'this task')}? Please say yes or no.",
                "tool": "delete_task",
            }
        if len(candidates) > 1:
            pending_task_deletions[user_id] = {
                "mode": "choose",
                "search_term": search_term,
                "task_ids": [task["id"] for task in candidates],
            }
            labels = ", ".join(task.get("title", "Untitled task") for task in candidates)
            return {
                "status": "needs_clarification",
                "answer": f"More than one task matches: {labels}. Which one should I delete?",
                "tool": "delete_task",
            }
        return {
            "status": "needs_clarification",
            "answer": "I couldn't find that task. Please give me its title, or say cancel.",
            "tool": "delete_task",
        }
    elif pending and pending.get("mode") == "choose":
        candidates = [
            task for task in resolve_task_candidates(text, user_id)
            if task["id"] in pending["task_ids"]
        ]
        normalized = text.strip().casefold()
        if normalized in {"first", "the first one"} and pending["task_ids"]:
            candidates = resolve_task_candidates(pending["task_ids"][0], user_id)
        elif normalized in {"second", "the second one"} and len(pending["task_ids"]) > 1:
            candidates = resolve_task_candidates(pending["task_ids"][1], user_id)
        if len(candidates) == 1:
            pending_task_deletions[user_id] = {
                "mode": "confirm",
                "task_id": candidates[0]["id"],
                "title": candidates[0].get("title", "this task"),
            }
            return {
                "status": "needs_confirmation",
                "answer": f"Are you sure you want to delete {candidates[0].get('title', 'this task')}? Please say yes or no.",
                "tool": "delete_task",
            }
        if len(candidates) > 1:
            return {
                "status": "needs_clarification",
                "answer": "That still matches more than one task. Please give me a more specific title.",
                "tool": "delete_task",
            }
        pending_task_deletions.pop(user_id, None)

    is_voice_note_request, voice_note_text = _parse_voice_note_request(text)
    if user_id in pending_voice_notes:
        normalized_text = text.strip().casefold().strip(".,!? ")
        if normalized_text in {"cancel", "never mind", "nevermind", "no"}:
            pending_voice_notes.discard(user_id)
            return {"status": "cancelled", "answer": "Okay, I won't save a voice note."}
        pending_voice_notes.discard(user_id)
        note_text = voice_note_text if is_voice_note_request else text.strip()
        if not note_text:
            pending_voice_notes.add(user_id)
            return {
                "status": "needs_clarification",
                "answer": "What would you like me to save in the voice note?",
                "tool": "save_voice_note",
            }
        response = _handle_tool_call("save_voice_note", {"transcript": note_text}, user_id, source)
        _remember_turn(session_id, user_id, text, response["answer"])
        return response
    elif is_voice_note_request:
        if not voice_note_text:
            pending_voice_notes.add(user_id)
            return {
                "status": "needs_clarification",
                "answer": "What would you like me to save in the voice note?",
                "tool": "save_voice_note",
            }
        response = _handle_tool_call(
            "save_voice_note",
            {"transcript": voice_note_text},
            user_id,
            source,
        )
        _remember_turn(session_id, user_id, text, response["answer"])
        return response

    study_command = interpret_command(text)
    pending_study = pending_study_sessions.get(user_id)
    if pending_study:
        subject_choice = text.strip().casefold().strip(".,;:!? ")
        subject_choice = re.sub(r"^(?:use|choose|the|subject)\s+", "", subject_choice)
        subject_choice = re.sub(r"\s+(?:please|thanks?)$", "", subject_choice).strip(".,;:!? ")
        selected_subject = next(
            (
                subject for subject in list_subjects(user_id)
                if subject["name"].casefold() == subject_choice
            ),
            None,
        )
        if selected_subject:
            pending_study_sessions.pop(user_id, None)
            response = _handle_tool_call(
                "start_study_session",
                {
                    "subject": selected_subject["name"],
                    "duration_minutes": pending_study["duration_minutes"],
                },
                user_id,
                source,
            )
            _remember_turn(session_id, user_id, text, response["answer"])
            return response
        if subject_choice in {"cancel", "never mind", "nevermind"}:
            pending_study_sessions.pop(user_id, None)
            return {"status": "cancelled", "answer": "Okay, I won't start a study session."}
        if study_command is None and len(subject_choice.split()) <= 3:
            response = _study_subject_clarification(
                user_id,
                pending_study["duration_minutes"],
            )
            _remember_turn(session_id, user_id, text, response["answer"])
            return response
        pending_study_sessions.pop(user_id, None)

    if study_command and study_command[0] in {
        "start_study_session",
        "pause_study_session",
        "resume_study_session",
        "stop_study_session",
    }:
        tool_name, arguments = study_command
        if tool_name == "start_study_session" and not arguments.get("subject"):
            duration_minutes = int(arguments["duration_minutes"])
            pending_study_sessions[user_id] = {"duration_minutes": duration_minutes}
            response = _study_subject_clarification(user_id, duration_minutes)
            _remember_turn(session_id, user_id, text, response["answer"])
            return response
        pending_study_sessions.pop(user_id, None)
        response = _handle_tool_call(tool_name, arguments, user_id, source)
        _remember_turn(session_id, user_id, text, response["answer"])
        return response

    delete_target = mcp_module.parse_task_delete_request(text)
    if delete_target is not None:
        if not delete_target:
            pending_task_deletions[user_id] = {"mode": "target"}
            return {
                "status": "needs_clarification",
                "answer": "Which task should I delete? Tell me its title, and I'll ask you to confirm before deleting it.",
                "tool": "delete_task",
            }
        response = _handle_tool_call(
            "delete_task",
            {"task_id": delete_target},
            user_id,
            source,
        )
        _remember_turn(session_id, user_id, text, response["answer"])
        return response

    if study_command:
        tool_name, arguments = study_command
        response = _handle_tool_call(tool_name, arguments, user_id, source)
        _remember_turn(session_id, user_id, text, response["answer"])
        return response

    api_key = os.getenv("OPENAI_API_KEY")
    if api_key:
        base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        model = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
        instructions = (
            SYSTEM_PROMPT
            + " Use the supplied tools for every action and every request for saved tasks, subjects, due dates, "
            "or study statistics. Never invent statistics, dates, subject names, or task data; use tool results only. "
            "For study sessions, honor the requested duration in minutes or hours; Deep Work is 90 minutes, "
            "Rest & Review is 10 minutes, Quick Burst is 15 minutes, and Pomodoro is 25 minutes. "
            "If no subject is specified, ask which existing subject to use. Treat pause and stop as different "
            "actions; use pause_study_session for a pause request and never stop a session to pause it. "
            "A task can be created only after an explicit request to add/create/schedule it; "
            "'I need to understand recursion' is not a task request. "
            "Use list_subjects to choose an existing subject; never create or guess subjects. "
            "Use get_user_overview for questions about stored levels, XP, streaks, study summaries, or app-data context. "
            "Use search_tasks when the user filters tasks by subject, date, overdue status, priority, or task status; "
            "never list all tasks when a filter was requested. "
            "Use get_top_priority_task when asked what task matters most or what to work on first. "
            "Use get_voice_notes to retrieve saved notes. Save voice-note text only after an explicit save request. "
            "If a task search matches multiple tasks, ask which one. Never delete until the user confirms in a later turn."
        )
        messages = [{"role": "system", "content": instructions}]
        history = [] if user_id == "local-user" and use_supabase() else get_memory_messages(
            session_id,
            limit=8,
            user_id=user_id,
        )
        messages.extend(
            {"role": item["role"], "content": item["content"]}
            for item in history
            if item.get("role") in {"user", "assistant"}
            and isinstance(item.get("content"), str)
        )
        messages.append({"role": "user", "content": text})
        payload = {
            "model": model,
            "messages": messages,
            "tools": OPENAI_TOOL_DEFINITIONS,
            "tool_choice": "auto",
            "temperature": 0.2,
            "max_completion_tokens": 512,
        }
        try:
            ai_started_at = time.perf_counter()
            try:
                if on_ai_text is None:
                    choice = await request_ai_completion(base_url, payload)
                else:
                    choice = await request_ai_completion_stream(
                        base_url,
                        payload,
                        on_ai_text,
                    )
            finally:
                if timings is not None:
                    timings["ai_ms"] = round(
                        (time.perf_counter() - ai_started_at) * 1000
                    )
            message = choice["message"]
            tool_calls = message.get("tool_calls") or []
            if tool_calls:
                if len(tool_calls) > 1:
                    logger.warning("AI requested multiple tools; processing only the first tool call.")
                function = tool_calls[0]["function"]
                raw_arguments = function.get("arguments", "{}")
                arguments = json.loads(raw_arguments) if isinstance(raw_arguments, str) else raw_arguments
                tool_name = function["name"]
                result = _handle_tool_call(tool_name, arguments, user_id, source)
                _remember_turn(session_id, user_id, text, result["answer"])
                return result
            answer = (message.get("content") or "").strip()
            fallback = interpret_command(text)
            if fallback and fallback[0] == "get_study_stats":
                result = _handle_tool_call(fallback[0], fallback[1], user_id, source)
                _remember_turn(session_id, user_id, text, result["answer"])
                return result
            if answer:
                answer = ensure_terminal_punctuation(clean_for_speech(answer) or answer)
                _remember_turn(session_id, user_id, text, answer)
                return {"status": "answered", "answer": answer}
            raise ValueError("AI returned neither a reply nor a tool call.")
        except httpx.HTTPStatusError as error:
            logger.error(
                "AI conversation routing failed (provider HTTP %s)",
                error.response.status_code,
            )
            if on_ai_text is not None:
                raise
        except Exception as error:
            logger.error(
                "AI conversation routing failed (%s)",
                type(error).__name__,
            )
            if on_ai_text is not None:
                raise

    fallback_command = interpret_command(text)
    if fallback_command:
        tool_name, arguments = fallback_command
        response = _handle_tool_call(tool_name, arguments, user_id, source)
        _remember_turn(session_id, user_id, text, response["answer"])
        return response
    if not api_key:
        return {
            "status": "not_configured",
            "answer": "The AI tutor is not configured. Set OPENAI_API_KEY in the backend environment.",
        }
    return {"status": "error", "answer": "The AI assistant is unavailable right now. Please try again later."}


def _authenticated_websocket_user(websocket: WebSocket) -> dict[str, Any]:
    if has_valid_device_token(websocket):
        return current_user(websocket)

    authorization = websocket.headers.get("authorization", "")
    if not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Authentication is required.")

    token = authorization.split(" ", 1)[1].strip()
    session = chip_auth_sessions.get(token)
    if session and session["expires_at"] > time.time():
        return session["user"]
    if session:
        chip_auth_sessions.pop(token, None)

    if not os.getenv("SUPABASE_URL") or not os.getenv("SUPABASE_KEY"):
        raise HTTPException(status_code=401, detail="Authentication is required.")
    return current_user(websocket)


def _request_id(value: Any) -> str:
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,48}", value):
        return value
    return secrets.token_hex(12)


def _log_voice_request(
    request_id: str,
    timings: dict[str, int],
    total_ms: int,
    status: str,
) -> None:
    logger.info(
        "voice_request id=%s stt_ms=%d ai_ms=%d tts_ms=%d total_ms=%d status=%s",
        request_id,
        timings.get("stt_ms", 0),
        timings.get("ai_ms", 0),
        timings.get("tts_ms", 0),
        total_ms,
        status,
    )


def _defer_http_voice_log(
    request_id: str,
    timings: dict[str, int],
    request_started_at: float,
    status: str,
) -> None:
    now = time.perf_counter()
    expired_ids = [
        key for key, value in pending_http_voice_metrics.items()
        if now - value["stored_at"] > 300
    ]
    for key in expired_ids:
        pending_http_voice_metrics.pop(key, None)
    while len(pending_http_voice_metrics) >= 128:
        pending_http_voice_metrics.pop(next(iter(pending_http_voice_metrics)))
    pending_http_voice_metrics[request_id] = {
        "timings": dict(timings),
        "request_started_at": request_started_at,
        "status": status,
        "stored_at": now,
    }


def _finish_http_voice_log(
    request_id: str,
    tts_ms: int,
    status: str,
    tts_started_at: float,
) -> None:
    metrics = pending_http_voice_metrics.pop(request_id, None)
    timings = metrics["timings"] if metrics else {"stt_ms": 0, "ai_ms": 0}
    timings["tts_ms"] = tts_ms
    request_started_at = (
        metrics["request_started_at"] if metrics else tts_started_at
    )
    total_ms = round((time.perf_counter() - request_started_at) * 1000)
    _log_voice_request(request_id, timings, total_ms, status)


def _complete_sentences(text: str) -> tuple[list[str], str]:
    sentences = []
    remaining = text
    while True:
        match = re.search(r"[.!?](?:[\"')\]]?)(?:\s+)", remaining)
        if match is None:
            break
        sentence = remaining[:match.end()].strip()
        if sentence:
            sentences.append(sentence)
        remaining = remaining[match.end():]
    return sentences, remaining


@app.websocket("/ws/voice")
async def voice_websocket_endpoint(websocket: WebSocket):
    request_id = secrets.token_hex(12)
    request_started_at = time.perf_counter()
    timings = {"stt_ms": 0, "ai_ms": 0, "tts_ms": 0}
    outcome = "error"
    error_step = "authentication"
    tts_task: Optional[asyncio.Task[None]] = None
    tts_started_at: Optional[float] = None

    try:
        user = _authenticated_websocket_user(websocket)
    except HTTPException:
        logger.error("voice_request id=%s step=authentication failed", request_id)
        _log_voice_request(
            request_id,
            timings,
            round((time.perf_counter() - request_started_at) * 1000),
            "error",
        )
        await websocket.close(code=1008, reason="Authentication required.")
        return

    await websocket.accept()
    try:
        error_step = "protocol"
        start_message = await websocket.receive_json()
        if not isinstance(start_message, dict) or start_message.get("type") != "start":
            raise ValueError("Expected a start message.")

        request_id = _request_id(start_message.get("request_id"))
        audio = bytearray()
        audio_ended = False
        while not audio_ended:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                raise WebSocketDisconnect(message.get("code", 1000))
            if message.get("bytes") is not None:
                audio.extend(message["bytes"])
                if len(audio) > 320000:
                    raise ValueError("Audio exceeds the 10-second capture limit.")
                continue
            text_message = message.get("text")
            if text_message is None:
                continue
            control = json.loads(text_message)
            if isinstance(control, dict) and control.get("type") == "audio_end":
                audio_ended = True
            else:
                raise ValueError("Unexpected voice-stream control message.")

        if not audio or len(audio) % 2:
            raise ValueError("Audio must contain non-empty 16-bit PCM samples.")

        await websocket.send_json({"type": "request_started", "request_id": request_id})
        error_step = "stt"
        started_at = time.perf_counter()
        try:
            transcript = await run_in_threadpool(transcribe_pcm, bytes(audio))
        finally:
            timings["stt_ms"] = round((time.perf_counter() - started_at) * 1000)
        if transcript is None:
            raise RuntimeError("Speech recognition is not configured.")
        if not transcript:
            outcome = "no_speech"
            await websocket.send_json({"type": "complete", "status": outcome})
            return

        error_step = "tts"
        settings = await run_in_threadpool(get_audio_settings, user["id"])
        sentence_queue: asyncio.Queue[Optional[str]] = asyncio.Queue()
        ai_text_received = False
        sentence_index = 0

        async def on_ai_text(delta: str) -> None:
            nonlocal ai_text_received
            ai_text_received = True
            await sentence_queue.put(delta)

        async def synthesize_and_send(sentence: str) -> None:
            nonlocal tts_started_at, sentence_index
            spoken = clean_for_speech(sentence).strip()
            if not spoken:
                return
            spoken = ensure_terminal_punctuation(spoken)
            if tts_started_at is None:
                tts_started_at = time.perf_counter()
                await websocket.send_json({
                    "type": "tts_start",
                    "sample_rate": TTS_SAMPLE_RATE,
                    "channels": 1,
                    "encoding": "pcm_s16le",
                })
            sentence_index += 1
            await websocket.send_json({
                "type": "sentence_start",
                "index": sentence_index,
                "text": spoken,
            })
            pcm_audio = await run_in_threadpool(
                synthesize_speech_pcm,
                spoken,
                settings["tts_voice"],
                settings.get("tts_rate", DEFAULT_TTS_RATE),
            )
            pcm_audio = await run_in_threadpool(
                apply_speaker_volume,
                pcm_audio,
                settings["speaker_volume"],
            )
            if not pcm_audio or len(pcm_audio) % 2:
                raise RuntimeError("TTS returned invalid PCM audio.")
            for offset in range(0, len(pcm_audio), 4096):
                chunk = pcm_audio[offset:offset + 4096]
                if len(chunk) % 2:
                    chunk = chunk[:-1]
                if chunk:
                    await websocket.send_bytes(chunk)
            await websocket.send_json({
                "type": "sentence_end",
                "index": sentence_index,
            })

        async def stream_sentences() -> None:
            pending = ""
            while True:
                delta = await sentence_queue.get()
                if delta is None:
                    break
                pending += delta
                sentences, pending = _complete_sentences(pending)
                for sentence in sentences:
                    await synthesize_and_send(sentence)
            if pending.strip():
                await synthesize_and_send(pending)
            if tts_started_at is not None:
                await websocket.send_json({"type": "tts_end"})

        tts_task = asyncio.create_task(stream_sentences())
        error_step = "ai"
        result = await route_conversation_message(
            transcript,
            user["id"],
            start_message.get("session_id") or user["id"],
            source="device",
            on_ai_text=on_ai_text,
            timings=timings,
        )
        if not ai_text_received and result.get("answer"):
            await sentence_queue.put(result["answer"])
        await sentence_queue.put(None)
        error_step = "tts"
        await tts_task
        timings["tts_ms"] = (
            round((time.perf_counter() - tts_started_at) * 1000)
            if tts_started_at is not None else 0
        )
        outcome = str(result.get("status", "answered"))
        await websocket.send_json({
            "type": "complete",
            "status": outcome,
            "has_audio": sentence_index > 0,
            "request_id": request_id,
        })
    except WebSocketDisconnect:
        outcome = "disconnected"
        if tts_task is not None and not tts_task.done():
            tts_task.cancel()
            try:
                await tts_task
            except asyncio.CancelledError:
                pass
        raise
    except Exception as error:
        if tts_task is not None:
            if not tts_task.done():
                tts_task.cancel()
                try:
                    await tts_task
                except asyncio.CancelledError:
                    pass
            elif not tts_task.cancelled():
                task_error = tts_task.exception()
                if task_error is not None and error_step != "tts":
                    logger.error(
                        "voice_request id=%s step=tts failed (%s)",
                        request_id,
                        type(task_error).__name__,
                    )
        logger.error(
            "voice_request id=%s step=%s failed (%s)",
            request_id,
            error_step,
            type(error).__name__,
        )
        try:
            await websocket.send_json({
                "type": "error",
                "step": error_step,
                "message": "The voice request could not be completed.",
                "request_id": request_id,
            })
        except (RuntimeError, WebSocketDisconnect):
            pass
    finally:
        total_ms = round((time.perf_counter() - request_started_at) * 1000)
        if tts_started_at is not None and timings["tts_ms"] == 0:
            timings["tts_ms"] = round(
                (time.perf_counter() - tts_started_at) * 1000
            )
        logger.info(
            "voice_request id=%s stt_ms=%d ai_ms=%d tts_ms=%d total_ms=%d status=%s",
            request_id,
            timings["stt_ms"],
            timings["ai_ms"],
            timings["tts_ms"],
            total_ms,
            outcome,
        )


@app.post("/chat", response_model=ChatResponse)
async def chat(req: ChatRequest, request: Request):
    if req.device_id == "esp32-s3" and req.text.strip().casefold() == "boot":
        return ChatResponse(reply="Backend connected.", status="ok", intent="health_check", device_id=req.device_id)

    user = current_user(request)
    source = "esp32" if (req.device_id and "esp" in req.device_id.lower()) else "web"
    session_id = req.session_id or user["id"]
    device_source = "device" if has_valid_device_token(request) else "web"
    result = await route_conversation_message(req.text, user["id"], session_id, device_source)
    status = "ok" if result["status"] in {"action_completed", "answered", "needs_confirmation", "needs_clarification", "cancelled"} else result["status"]
    intent = "command" if result.get("tool") else "general"
    if source == "esp32":
        await manager.broadcast({
            "reply": result["answer"],
            "transcript": req.text,
            "status": result["status"],
            "tool": result.get("tool"),
            "source": source,
            "device_id": req.device_id,
        })
    return ChatResponse(reply=result["answer"], status=status, intent=intent, device_id=req.device_id)


@app.post("/ask", response_model=AskResponse)
async def ask(req: AskRequest, request: Request):
    user = current_user(request)
    question = req.question.strip()
    if not question:
        return AskResponse(status="error", answer="Please ask a question.", device_id=req.device_id)
    result = await route_conversation_message(question, user["id"], req.session_id or user["id"])
    return AskResponse(status=result["status"], answer=result["answer"], device_id=req.device_id)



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
        "max_completion_tokens": 512,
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


@app.get("/mcp/tools")
def list_mcp_tools():
    return {"tools": TOOL_DEFINITIONS}

@app.post("/mcp/call")
def call_mcp_tool(req: ToolCallRequest, request: Request):
    user = current_user(request)
    try:
        result = call_tool(req.name, req.arguments, user["id"], strict_subject=True)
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
        allowed = {"title", "due_date", "priority", "subject", "subject_id", "notes", "status"}
        if not set(req.arguments).issubset(allowed):
            raise ValueError("Unexpected task field.")
        result = create_task(**req.arguments, user_id=user["id"])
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
        call_tool("delete_task", {"task_id": task_id}, user["id"], confirm_delete=True)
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
    request_id = _request_id(request.headers.get("x-request-id"))
    request_started_at = time.perf_counter()
    timings = {"stt_ms": 0, "ai_ms": 0, "tts_ms": 0}
    try:
        user = current_user(request)
    except HTTPException:
        logger.error("voice_request id=%s step=authentication failed", request_id)
        _log_voice_request(
            request_id,
            timings,
            round((time.perf_counter() - request_started_at) * 1000),
            "error",
        )
        raise
    device_id = request.headers.get("x-device-id") or "unknown"
    content_type = request.headers.get("content-type", "")
    if content_type.split(";", 1)[0].lower() != "audio/pcm":
        logger.error("voice_request id=%s step=protocol failed", request_id)
        _log_voice_request(
            request_id,
            timings,
            round((time.perf_counter() - request_started_at) * 1000),
            "error",
        )
        return AudioResponse(
            status="error",
            message="Expected audio/pcm audio data.",
            bytes_received=0,
            device_id=device_id,
        )

    audio_bytes = await request.body()
    if not audio_bytes or len(audio_bytes) % 2:
        logger.error("voice_request id=%s step=stt failed (invalid_audio)", request_id)
        _log_voice_request(
            request_id,
            timings,
            round((time.perf_counter() - request_started_at) * 1000),
            "error",
        )
        return AudioResponse(
            status="error",
            message="Audio must contain non-empty 16-bit PCM samples.",
            bytes_received=len(audio_bytes),
            device_id=device_id,
        )

    started_at = time.perf_counter()
    try:
        transcript = await run_in_threadpool(transcribe_pcm, audio_bytes)
    except Exception as error:
        timings["stt_ms"] = round((time.perf_counter() - started_at) * 1000)
        logger.error(
            "voice_request id=%s step=stt failed (%s)",
            request_id,
            type(error).__name__,
        )
        _log_voice_request(
            request_id,
            timings,
            round((time.perf_counter() - request_started_at) * 1000),
            "error",
        )
        return AudioResponse(
            status="error",
            message="Speech recognition failed.",
            bytes_received=len(audio_bytes),
            device_id=device_id,
        )
    timings["stt_ms"] = round((time.perf_counter() - started_at) * 1000)
    if transcript is None:
        _log_voice_request(
            request_id,
            timings,
            round((time.perf_counter() - request_started_at) * 1000),
            "unavailable",
        )
        return AudioResponse(
            status="accepted",
            message="Audio received; speech recognition is not configured.",
            bytes_received=len(audio_bytes),
            device_id=device_id,
        )

    if not transcript:
        _log_voice_request(
            request_id,
            timings,
            round((time.perf_counter() - request_started_at) * 1000),
            "no_speech",
        )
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
            _defer_http_voice_log(
                request_id,
                timings,
                request_started_at,
                "needs_clarification",
            )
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
            logger.warning(
                "Could not save an ESP32 voice note (%s)",
                type(error).__name__,
            )
            _defer_http_voice_log(request_id, timings, request_started_at, "error")
            return AudioResponse(
                status="error",
                message=f"Could not save the voice note: {error}",
                bytes_received=len(audio_bytes),
                transcript=note_text,
                answer="I couldn't save that voice note. Please try again.",
                device_id=request.headers.get("x-device-id"),
            )
        _defer_http_voice_log(request_id, timings, request_started_at, "note_saved")
        return AudioResponse(
            status="note_saved",
            message="Voice note saved.",
            bytes_received=len(audio_bytes),
            transcript=note_text,
            answer="I saved that voice note. You can open Voice Notes in the web app.",
            action={"type": "save_voice_note", "note_id": note["id"]},
            device_id=request.headers.get("x-device-id"),
        )

    device_source = "device" if has_valid_device_token(request) else "web"
    result = await route_conversation_message(
        transcript,
        user["id"],
        user["id"],
        device_source,
        timings=timings,
    )
    answer = result["answer"]
    audio_status = "answered" if result["status"] == "needs_clarification" else result["status"]
    if result["status"] == "error":
        logger.error("voice_request id=%s step=ai failed", request_id)
    _defer_http_voice_log(request_id, timings, request_started_at, audio_status)
    resp = AudioResponse(
        status=audio_status,
        message=answer,
        bytes_received=len(audio_bytes),
        transcript=transcript,
        answer=answer,
        action=result.get("action"),
        device_id=request.headers.get("x-device-id"),
    )
    await manager.broadcast({
        "event_id": event_id,
        "reply": answer,
        "transcript": transcript,
        "status": audio_status,
        "tool": result.get("tool"),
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
            source = payload.get("source", "web")
            if not text:
                continue
            user = current_user(websocket)
            session_id = payload.get("session_id") or user["id"]
            device_source = "device" if has_valid_device_token(websocket) else "web"
            result = await route_conversation_message(text, user["id"], session_id, device_source)

            await websocket.send_text(json.dumps({
                "reply": result["answer"],
                "transcript": text,
                "status": result["status"],
                "tool": result.get("tool"),
                "source": source,
                "device_id": device_id,
            }))
    except WebSocketDisconnect:
        manager.disconnect(websocket)
