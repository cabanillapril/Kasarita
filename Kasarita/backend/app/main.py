import asyncio
import io
import logging
import os
import re
import secrets
import sqlite3
import time
import sys
from threading import Lock
import wave
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo
from array import array
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
import httpx
from pydantic import BaseModel, Field
from pywebpush import WebPushException, webpush
import json
from starlette.concurrency import run_in_threadpool
from typing import Any, Awaitable, Callable, Literal, Optional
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
    delete_memory_message,
    enroll_chip,
    get_enrolled_chip,
    normalize_chip_uid,
    unlink_chip,
    verify_chip,
    use_supabase,
    get_audio_settings,
    save_audio_settings,
    DEFAULT_STT_MODEL,
    STT_MODELS,
    DEFAULT_TTS_RATE,
    DEFAULT_TTS_VOICE,
    TTS_RATES,
    get_study_progress,
    save_study_progress,
    refresh_gamification,
    create_subject,
    rename_subject,
    archive_subject,
    start_study_session,
    get_open_study_session,
    list_study_sessions,
    pause_study_session,
    resume_study_session,
    stop_study_session,
    cancel_study_session,
    save_voice_note,
    get_voice_notes,
    get_voice_note,
    delete_voice_note,
    update_voice_note,
)

load_dotenv(Path(__file__).resolve().parents[1] / ".env")
if not use_supabase():
    initialize_database()
logger = logging.getLogger("uvicorn.error")
TTS_SAMPLE_RATE = 16000
PIPER_LENGTH_SCALES = {"slow": 1.15, "fast": 0.85}

SYSTEM_PROMPT = (
    "You are Kasarita, a friendly study companion on a small voice device. Your words are spoken aloud. "
    "Be warm, natural, and brief, usually one to three sentences. Vary your wording. Use plain speech, "
    "with no markdown, lists, symbols, or raw timestamps. Say dates naturally, such as today, tomorrow, "
    "or January sixth. Use tools for all saved task, reminder, note, and statistics data; never invent it. "
    "Default tasks to unfinished and reminders to upcoming. Mention no more than three matching items at a time, "
    "then offer to continue. Resolve follow-ups from conversation context when unambiguous. Complete tasks when "
    "the user says they are done, and ask which item only when multiple items match. Confirm before deleting. "
    "Report success only after the tool succeeds, and explain tool failures plainly."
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
pending_task_completions: dict[str, dict[str, Any]] = {}
pending_reminder_actions: dict[str, dict[str, Any]] = {}
pending_item_type_choices: dict[str, dict[str, Any]] = {}
pending_analytics_questions: set[str] = set()
last_list_context: dict[str, dict[str, Any]] = {}
pending_study_sessions: dict[str, dict[str, Any]] = {}
pending_voice_notes: set[str] = set()
pending_http_voice_metrics: dict[str, dict[str, Any]] = {}
DEVICE_DISABLED_TIMER_TOOLS = frozenset({
    "start_study_session",
    "pause_study_session",
    "resume_study_session",
    "stop_study_session",
})
# ─────────────────────────────────────────────────────────────────────────────

app = FastAPI(title="Kasarita Backend", version="0.1.0")
active_chip_enrollment_scan: Optional[dict[str, Any]] = None
chip_enrollment_scan_lock = Lock()
device_sessions: dict[str, dict[str, Any]] = {}
device_sessions_lock = Lock()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

class PomodoroContextRequest(BaseModel):
    count: int = Field(ge=1, le=20)
    current_index: int = Field(ge=0, le=19)
    phase: Literal["focus", "break"]

class ChatRequest(BaseModel):
    text: str
    device_id: Optional[str] = None
    session_id: Optional[str] = None
    pomodoro_context: Optional[PomodoroContextRequest] = None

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
    stt_model: Optional[str] = Field(default=None, min_length=1, max_length=40)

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


class ReminderUpdateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=500)
    remind_at: Optional[str] = None


class VoiceNoteUpdateRequest(BaseModel):
    transcript: str = Field(min_length=1, max_length=100000)


class PushSubscriptionRequest(BaseModel):
    subscription: dict[str, Any]


class PushSubscriptionDeleteRequest(BaseModel):
    endpoint: str = Field(min_length=1, max_length=4000)


class PushPreferencesRequest(BaseModel):
    enabled: bool = True
    task: bool = True
    reminder: bool = True
    study: bool = True
    reward: bool = True


class PushNotificationRequest(BaseModel):
    type: Literal["task", "reminder", "study", "reward"]
    title: str = Field(min_length=1, max_length=200)
    message: str = Field(min_length=1, max_length=500)
    source_key: Optional[str] = Field(default=None, max_length=500)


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
    content = re.sub(
        r"^(?:about|that says|saying)\s+",
        "",
        match.group(1).strip().lstrip(".,;:!?- \t"),
        flags=re.IGNORECASE,
    )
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
        "Create a clear, student-friendly study reviewer from the supplied voice note. "
        "Use a clean title on the first line, followed by section headings and short explanations. "
        "Put each section heading on its own line and leave a blank line between the title and every section. "
        "Use bullet points for key points or grouped items. Include a short self-test with answers; "
        "number each self-test question in order and label its answer. "
        "Do not use Markdown headings, emphasis, backticks, or horizontal rules. "
        "Do not start the title with punctuation. "
        "If the note is a direct question or only names a topic, answer that question or explain the topic "
        "using accurate general knowledge instead of refusing or asking for another source. "
        "For notes containing specific source facts, preserve their meaning and do not invent source-specific details."
    )
    reviewer = await _generate_voice_note_content(
        system_prompt,
        note["transcript"],
        max_tokens=1800,
    )
    return _clean_voice_note_reviewer(reviewer)


def _clean_voice_note_reviewer(reviewer: str) -> str:
    text = re.sub(r"^\s*```[^\n]*\n|\n?```\s*$", "", reviewer.strip())
    cleaned_lines = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            if cleaned_lines and cleaned_lines[-1]:
                cleaned_lines.append("")
            continue
        if re.fullmatch(r"[-*_]{3,}", line):
            continue
        has_heading_marker = bool(re.match(r"^#{1,6}\s*", line))
        line = re.sub(r"^#{1,6}\s*", "", line)
        list_prefix = ""
        bullet_match = re.match(r"^[-*+•●▪]\s+", line)
        number_match = re.match(r"^(\d+[.)])\s+", line)
        if bullet_match:
            list_prefix = "• "
            line = line[bullet_match.end():]
        elif number_match:
            list_prefix = f"{number_match.group(1)} "
            line = line[number_match.end():]
        line = re.sub(r"^>\s?", "", line)
        line = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", line)
        line = re.sub(r"(\*\*|__|~~)(.*?)\1", r"\2", line)
        line = re.sub(r"[*_~`#]", "", line)
        line = re.sub(r"^[\s.,;:!?|—–-]+", "", line)
        line = re.sub(r"\s+", " ", line).strip()
        if line:
            is_section_heading = has_heading_marker or bool(
                re.fullmatch(
                    r"(?:definition|key points?|key concepts?|examples?|summary|self[- ]?test|answers?)\s*:?",
                    line,
                    flags=re.IGNORECASE,
                )
            )
            if is_section_heading and cleaned_lines and cleaned_lines[-1]:
                cleaned_lines.append("")
            cleaned_lines.append(f"{list_prefix}{line}")

    if cleaned_lines:
        cleaned_lines[0] = re.sub(r"^[\W_]+", "", cleaned_lines[0]).strip()
    return "\n".join(cleaned_lines).strip()


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/device/status")
def read_device_status(request: Request):
    user = current_user(request)
    device_id = active_device_for_user(user["id"])
    return {"connected": device_id is not None, "device_id": device_id}


@app.get("/notifications/push-config")
def read_push_config():
    public_key = os.getenv("VAPID_PUBLIC_KEY", "")
    if not public_key or not os.getenv("VAPID_PRIVATE_KEY"):
        raise HTTPException(
            status_code=503,
            detail=(
                "Browser push is not configured. Set VAPID_PUBLIC_KEY and "
                "VAPID_PRIVATE_KEY in backend/.env or the backend environment, "
                "then restart the API."
            ),
        )
    return {"public_key": public_key}


@app.post("/notifications/push-subscriptions")
def create_push_subscription(req: PushSubscriptionRequest, request: Request):
    user = current_user(request)
    try:
        _save_push_subscription(user["id"], req.subscription)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return {"status": "ok"}


@app.delete("/notifications/push-subscriptions")
def remove_push_subscription(req: PushSubscriptionDeleteRequest, request: Request):
    user = current_user(request)
    _delete_push_subscription(user["id"], req.endpoint)
    return {"status": "ok"}


@app.put("/notifications/preferences")
def update_push_preferences(req: PushPreferencesRequest, request: Request):
    user = current_user(request)
    _save_push_preferences(user["id"], req.model_dump())
    return {"status": "ok"}


@app.post("/notifications/push")
def send_push_notification_endpoint(req: PushNotificationRequest, request: Request):
    user = current_user(request)
    source_key = req.source_key or f"notification:{secrets.token_urlsafe(18)}"
    try:
        delivered, failed = _deliver_push_notification(
            user["id"],
            {"type": req.type, "title": req.title, "message": req.message},
            source_key,
        )
    except RuntimeError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    return {"status": "ok" if not failed else "partial", "delivered": delivered, "failed": failed}


@app.get("/settings/audio")
def read_audio_settings(request: Request):
    user = current_user(request)
    try:
        settings = _get_audio_settings_for_user(user["id"])
    except ValueError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    return {
        **settings,
        "tts_voices": available_tts_voices(),
        "stt_models": available_stt_models(),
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
    if "stt_model" in updates and updates["stt_model"] not in STT_MODELS:
        raise HTTPException(status_code=422, detail="Select an available speech recognition model.")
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


def _has_device_identity(request: Request) -> bool:
    return bool(
        request.headers.get("x-device-token")
        or request.headers.get("x-device-id")
    )


def has_valid_device_token(request: Request) -> bool:
    provided = request.headers.get("x-device-token", "")
    configured = os.getenv("KASARITA_DEVICE_TOKEN", "")
    device_id = request.headers.get("x-device-id", "")
    return bool(
        provided
        and configured
        and device_id
        and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", device_id)
        and secrets.compare_digest(provided, configured)
    )


def require_valid_device_token(request: Request) -> str:
    configured = os.getenv("KASARITA_DEVICE_TOKEN", "")
    if not configured:
        raise HTTPException(
            status_code=503,
            detail="Device authentication is not configured.",
        )
    provided = request.headers.get("x-device-token", "")
    if not provided or not secrets.compare_digest(provided, configured):
        raise HTTPException(status_code=401, detail="A valid device token is required.")
    device_id = request.headers.get("x-device-id", "")
    if not device_id:
        raise HTTPException(status_code=401, detail="A device ID is required.")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", device_id):
        raise HTTPException(status_code=400, detail="The device ID is invalid.")
    return device_id


def clear_device_session(
    device_id: str,
    expected_session: Optional[dict[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    with device_sessions_lock:
        session = device_sessions.get(device_id)
        if session is None or (
            expected_session is not None and session is not expected_session
        ):
            return None
        device_sessions.pop(device_id, None)

    user_id = session["user"]["id"]
    pending_task_deletions.pop(user_id, None)
    pending_task_completions.pop(user_id, None)
    pending_reminder_actions.pop(user_id, None)
    pending_item_type_choices.pop(user_id, None)
    pending_analytics_questions.discard(user_id)
    last_list_context.pop(user_id, None)
    pending_study_sessions.pop(user_id, None)
    pending_voice_notes.discard(user_id)
    return session


def clear_device_sessions_for_chip(user_id: str, chip_uid: str) -> None:
    with device_sessions_lock:
        sessions = list(device_sessions.items())
    for device_id, session in sessions:
        if (
            session["user"]["id"] == user_id
            and session["chip_uid"] == chip_uid
        ):
            clear_device_session(device_id, session)


def active_device_user(
    device_id: str,
    record_activity: bool = True,
) -> Optional[dict[str, Any]]:
    with device_sessions_lock:
        session = device_sessions.get(device_id)
    if session is None:
        return None

    if record_activity:
        with device_sessions_lock:
            if device_sessions.get(device_id) is session:
                session["last_activity_at"] = time.time()
    return session["user"]


def active_device_for_user(user_id: str) -> Optional[str]:
    with device_sessions_lock:
        device_ids = [
            device_id
            for device_id, session in device_sessions.items()
            if session["user"]["id"] == user_id
        ]
    for device_id in device_ids:
        if active_device_user(device_id, record_activity=False):
            return device_id
    return None


def current_user(
    request: Optional[Request],
    record_activity: bool = True,
) -> dict[str, Any]:
    if request is None:
        return {"id": "local-user", "email": None}
    if _has_device_identity(request):
        device_id = require_valid_device_token(request)
        user = active_device_user(
            device_id,
            record_activity=record_activity,
        )
        if user is None:
            raise HTTPException(
                status_code=401,
                detail="Tap your RFID card to sign in to this device.",
            )
        return user

    authorization = request.headers.get("authorization", "")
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


DEFAULT_PUSH_PREFERENCES = {
    "enabled": True,
    "task": True,
    "reminder": True,
    "study": True,
    "reward": True,
}


def _read_push_subscriptions(user_id: str) -> list[dict[str, Any]]:
    if use_supabase():
        rows = mcp_module.supabase_request(
            "GET",
            "push_subscriptions",
            params={"user_id": f"eq.{user_id}", "select": "subscription"},
        )
        return [row["subscription"] for row in rows]
    initialize_database()
    with mcp_module.connect() as connection:
        rows = connection.execute(
            "SELECT subscription_json FROM push_subscriptions WHERE user_id = ?",
            (user_id,),
        ).fetchall()
    return [json.loads(row["subscription_json"]) for row in rows]


def _read_push_preferences(user_id: str) -> dict[str, bool]:
    if use_supabase():
        rows = mcp_module.supabase_request(
            "GET",
            "push_preferences",
            params={"user_id": f"eq.{user_id}", "select": "preferences"},
        )
        stored = rows[0].get("preferences", {}) if rows else {}
    else:
        initialize_database()
        with mcp_module.connect() as connection:
            row = connection.execute(
                "SELECT preferences_json FROM push_preferences WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        stored = json.loads(row["preferences_json"]) if row else {}
    return {**DEFAULT_PUSH_PREFERENCES, **(stored or {})}


def _save_push_preferences(user_id: str, preferences: dict[str, bool]) -> None:
    now = datetime.now(timezone.utc).isoformat()
    if use_supabase():
        mcp_module.supabase_request(
            "POST",
            "push_preferences",
            params={"on_conflict": "user_id"},
            extra_headers={"Prefer": "resolution=merge-duplicates,return=representation"},
            json={"user_id": user_id, "preferences": preferences, "updated_at": now},
        )
        return
    initialize_database()
    with mcp_module.connect() as connection:
        connection.execute(
            """
            INSERT INTO push_preferences (user_id, preferences_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                preferences_json = excluded.preferences_json,
                updated_at = excluded.updated_at
            """,
            (user_id, json.dumps(preferences), now),
        )


def _save_push_subscription(user_id: str, subscription: dict[str, Any]) -> None:
    endpoint = subscription.get("endpoint")
    keys = subscription.get("keys")
    parsed_endpoint = urlparse(endpoint) if isinstance(endpoint, str) else None
    allowed_push_hosts = (
        "fcm.googleapis.com",
        "push.services.mozilla.com",
        "push.apple.com",
        "notify.windows.com",
    )
    allowed_host = bool(
        parsed_endpoint
        and parsed_endpoint.scheme == "https"
        and parsed_endpoint.hostname
        and any(
            parsed_endpoint.hostname == host or parsed_endpoint.hostname.endswith(f".{host}")
            for host in allowed_push_hosts
        )
    )
    if not allowed_host:
        raise ValueError("The browser returned an invalid push endpoint.")
    if not isinstance(keys, dict) or not keys.get("p256dh") or not keys.get("auth"):
        raise ValueError("The browser push subscription is missing encryption keys.")
    now = datetime.now(timezone.utc).isoformat()
    if use_supabase():
        mcp_module.supabase_request(
            "POST",
            "push_subscriptions",
            params={"on_conflict": "endpoint"},
            extra_headers={"Prefer": "resolution=merge-duplicates,return=representation"},
            json={
                "endpoint": endpoint,
                "user_id": user_id,
                "subscription": subscription,
                "created_at": now,
            },
        )
        return
    initialize_database()
    with mcp_module.connect() as connection:
        connection.execute(
            """
            INSERT INTO push_subscriptions (endpoint, user_id, subscription_json, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(endpoint) DO UPDATE SET
                user_id = excluded.user_id,
                subscription_json = excluded.subscription_json,
                created_at = excluded.created_at
            """,
            (endpoint, user_id, json.dumps(subscription), now),
        )


def _delete_push_subscription(user_id: str, endpoint: str) -> None:
    if use_supabase():
        mcp_module.supabase_request(
            "DELETE",
            "push_subscriptions",
            params={"user_id": f"eq.{user_id}", "endpoint": f"eq.{endpoint}"},
        )
        return
    initialize_database()
    with mcp_module.connect() as connection:
        connection.execute(
            "DELETE FROM push_subscriptions WHERE user_id = ? AND endpoint = ?",
            (user_id, endpoint),
        )


def _push_delivery_exists(user_id: str, notification_key: str) -> bool:
    if use_supabase():
        rows = mcp_module.supabase_request(
            "GET",
            "push_notification_deliveries",
            params={
                "user_id": f"eq.{user_id}",
                "notification_key": f"eq.{notification_key}",
                "select": "notification_key",
                "limit": "1",
            },
        )
        return bool(rows)
    initialize_database()
    with mcp_module.connect() as connection:
        return connection.execute(
            """
            SELECT 1 FROM push_notification_deliveries
            WHERE user_id = ? AND notification_key = ?
            """,
            (user_id, notification_key),
        ).fetchone() is not None


def _record_push_delivery(user_id: str, notification_key: str) -> None:
    now = datetime.now(timezone.utc).isoformat()
    if use_supabase():
        mcp_module.supabase_request(
            "POST",
            "push_notification_deliveries",
            json={
                "user_id": user_id,
                "notification_key": notification_key,
                "created_at": now,
            },
        )
        return
    initialize_database()
    with mcp_module.connect() as connection:
        connection.execute(
            """
            INSERT OR IGNORE INTO push_notification_deliveries
                (user_id, notification_key, created_at)
            VALUES (?, ?, ?)
            """,
            (user_id, notification_key, now),
        )


def _deliver_push_notification(
    user_id: str,
    notification: dict[str, Any],
    notification_key: str,
) -> tuple[int, int]:
    if use_supabase() and user_id == "local-user":
        return 0, 0

    preferences = _read_push_preferences(user_id)
    if not preferences.get("enabled") or not preferences.get(notification["type"]):
        return 0, 0
    subscriptions = _read_push_subscriptions(user_id)
    if not subscriptions or _push_delivery_exists(user_id, notification_key):
        return 0, 0

    private_key = os.getenv("VAPID_PRIVATE_KEY", "")
    if not private_key:
        raise RuntimeError("VAPID_PRIVATE_KEY is required to send browser push notifications.")
    subject = os.getenv("VAPID_SUBJECT", "mailto:admin@kasarita.local")
    payload = json.dumps({
        **notification,
        "url": "/",
        "key": notification_key,
    })
    delivered = 0
    failed = 0
    for subscription in subscriptions:
        endpoint = urlparse(subscription["endpoint"])
        claims = {
            "sub": subject,
            "aud": f"{endpoint.scheme}://{endpoint.netloc}",
        }
        try:
            webpush(
                subscription_info=subscription,
                data=payload,
                vapid_private_key=private_key,
                vapid_claims=claims,
                ttl=60,
            )
            delivered += 1
        except WebPushException as error:
            status_code = getattr(error.response, "status_code", None)
            if status_code in {404, 410}:
                _delete_push_subscription(user_id, subscription["endpoint"])
            else:
                failed += 1
                logger.warning(
                    "Web push delivery failed for one subscription (HTTP %s).",
                    status_code or "unknown",
                )
    if delivered:
        _record_push_delivery(user_id, notification_key)
    return delivered, failed


def _push_value_is_due(value: Any, now: datetime, today: date) -> bool:
    if not value:
        return False
    text = str(value).strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return text <= today.isoformat()
    try:
        due_at = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        logger.warning("Skipping a push reminder with an invalid date value.")
        return False
    if due_at.tzinfo is None:
        due_at = due_at.replace(tzinfo=ZoneInfo("Asia/Manila"))
    return due_at.astimezone(timezone.utc) <= now


def _open_unpaused_study_sessions() -> list[dict[str, Any]]:
    if use_supabase():
        return mcp_module.supabase_request(
            "GET",
            "study_sessions",
            params={
                "select": "id,user_id,started_at,duration_minutes,paused_at,paused_seconds",
                "ended_at": "is.null",
                "paused_at": "is.null",
                "limit": "1000",
            },
        )

    initialize_database()
    with mcp_module.connect() as connection:
        rows = connection.execute(
            """
            SELECT id, user_id, started_at, duration_minutes, paused_at, paused_seconds
            FROM study_sessions
            WHERE ended_at IS NULL AND paused_at IS NULL
            """
        ).fetchall()
    return [dict(row) for row in rows]


def push_due_notifications() -> None:
    now = datetime.now(timezone.utc)
    today = mcp_module.manila_today(now)
    if use_supabase():
        reminders = mcp_module.supabase_request(
            "GET",
            "reminders",
            params={
                "user_id": "not.is.null",
                "select": "id,user_id,title,remind_at,status",
                "limit": "1000",
            },
        )
        tasks = mcp_module.supabase_request(
            "GET",
            "tasks",
            params={
                "user_id": "not.is.null",
                "select": "id,user_id,title,due_date,status",
                "limit": "1000",
            },
        )
    else:
        initialize_database()
        with mcp_module.connect() as connection:
            reminders = [
                dict(row)
                for row in connection.execute(
                    """
                    SELECT id, coalesce(user_id, 'local-user') AS user_id,
                        title, remind_at, status
                    FROM reminders
                    """
                ).fetchall()
            ]
            tasks = [
                dict(row)
                for row in connection.execute(
                    """
                    SELECT id, coalesce(user_id, 'local-user') AS user_id,
                        title, due_date, status
                    FROM tasks
                    """
                ).fetchall()
            ]

    for reminder in reminders:
        if (
            str(reminder.get("status", "pending")).casefold() == "completed"
            or not _push_value_is_due(reminder.get("remind_at"), now, today)
        ):
            continue
        user_id = str(reminder.get("user_id") or "local-user")
        key = f"reminder-due:{reminder['id']}:{reminder.get('remind_at')}"
        _deliver_push_notification(
            user_id,
            {"type": "reminder", "title": "Reminder due", "message": reminder["title"]},
            key,
        )

    for task in tasks:
        if (
            str(task.get("status", "")).casefold() in {"done", "completed"}
            or not _push_value_is_due(task.get("due_date"), now, today)
        ):
            continue
        user_id = str(task.get("user_id") or "local-user")
        key = f"task-due:{task['id']}:{task.get('due_date')}"
        _deliver_push_notification(
            user_id,
            {"type": "task", "title": "Task due", "message": task["title"]},
            key,
        )

    for session in _open_unpaused_study_sessions():
        if mcp_module.study_session_remaining_seconds(session, now) > 0:
            continue

        user_id = str(session["user_id"])
        session_id = str(session["id"])
        duration_minutes = int(session.get("duration_minutes") or 25)
        notification_key = f"study-session-complete:{session_id}"
        _, failed = _deliver_push_notification(
            user_id,
            {
                "type": "study",
                "title": "Study session complete",
                "message": f"Your {duration_minutes}-minute focus session is complete.",
            },
            notification_key,
        )
        if failed:
            continue

        try:
            mcp_module.stop_study_session(user_id, session_id)
        except (mcp_module.ConflictError, mcp_module.NotFoundError):
            continue


async def _push_delivery_loop() -> None:
    while True:
        try:
            await run_in_threadpool(push_due_notifications)
        except (ValueError, sqlite3.Error, httpx.HTTPError, RuntimeError) as error:
            logger.exception("Background push delivery failed: %s", error)
        await asyncio.sleep(60)


push_delivery_task: Optional[asyncio.Task] = None


@app.on_event("startup")
async def start_push_delivery():
    global push_delivery_task
    if os.getenv("VAPID_PRIVATE_KEY") and os.getenv("VAPID_PUBLIC_KEY"):
        push_delivery_task = asyncio.create_task(_push_delivery_loop())


@app.on_event("shutdown")
async def stop_push_delivery():
    global push_delivery_task
    if push_delivery_task:
        push_delivery_task.cancel()
        try:
            await push_delivery_task
        except asyncio.CancelledError:
            pass
        push_delivery_task = None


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
    pomodoro: bool = False


def raise_study_api_error(error: ValueError) -> None:
    known_status = getattr(error, "status_code", None)
    if known_status in {404, 409}:
        raise HTTPException(status_code=known_status, detail=str(error)) from error
    detail = str(error)
    status_code = 503 if "supabase" in detail.lower() or "could not reach" in detail.lower() else 422
    raise HTTPException(status_code=status_code, detail=detail) from error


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
    is_device_request = _has_device_identity(request)
    if is_device_request:
        device_id = require_valid_device_token(request)
        user = active_device_user(device_id, record_activity=False)
        if user is None:
            return {"session": None, "device_user": None}
    else:
        user = current_user(request)

    session = None
    session = get_open_study_session(user["id"])
    if session is None:
        response = {"session": None}
    else:
        remaining_seconds = mcp_module.study_session_remaining_seconds(session)
        session = {
            **session,
            "remaining_seconds": remaining_seconds,
            "is_paused": bool(session.get("paused_at")),
        }
        response = {"session": session}

    if is_device_request:
        response["device_user"] = {"name": user.get("name") or "Student"}
    return response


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
            pomodoro=req.pomodoro,
        )
        return {"session": session}
    except ValueError as error:
        raise_study_api_error(error)


@app.post("/study-sessions/{session_id}/pause")
def pause_study_session_endpoint(session_id: str, request: Request):
    user = current_user(request)
    try:
        return {"session": pause_study_session(user["id"], session_id)}
    except ValueError as error:
        raise_study_api_error(error)


@app.post("/study-sessions/{session_id}/resume")
def resume_study_session_endpoint(session_id: str, request: Request):
    user = current_user(request)
    try:
        return {"session": resume_study_session(user["id"], session_id)}
    except ValueError as error:
        raise_study_api_error(error)


@app.post("/study-sessions/{session_id}/stop")
def stop_study_session_endpoint(session_id: str, request: Request):
    user = current_user(request)
    try:
        return {"session": stop_study_session(user["id"], session_id)}
    except ValueError as error:
        raise_study_api_error(error)


@app.delete("/study-sessions/{session_id}")
def cancel_study_session_endpoint(session_id: str, request: Request):
    user = current_user(request)
    try:
        cancel_study_session(user["id"], session_id)
        return {"status": "ok", "session_id": session_id}
    except ValueError as error:
        raise_study_api_error(error)


@app.post("/auth/chip/enroll")
def enroll_user_chip(req: ChipRequest, request: Request):
    user = current_user(request)
    try:
        previous = get_enrolled_chip(user["id"])
        chip = enroll_chip(user["id"], req.chip_uid)
        previous_uid = previous.get("chip_uid") if previous else None
        if previous_uid and previous_uid != chip.get("chip_uid"):
            clear_device_sessions_for_chip(user["id"], previous_uid)
        return {"status": "ok", "chip": chip}
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.get("/auth/chip/enroll")
def read_user_chip(request: Request):
    user = current_user(request)
    try:
        chip = get_enrolled_chip(user["id"])
    except ValueError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    return {"chip_uid": chip["chip_uid"] if chip else None}


@app.delete("/auth/chip/enroll")
def unlink_user_chip(request: Request):
    user = current_user(request)
    try:
        chip = get_enrolled_chip(user["id"])
        if not chip:
            return {"status": "ok", "unlinked": False}
        unlinked = unlink_chip(user["id"], chip["chip_uid"])
    except ValueError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error

    if unlinked:
        clear_device_sessions_for_chip(user["id"], chip["chip_uid"])
    return {"status": "ok", "unlinked": unlinked}


@app.post("/auth/chip/enroll/scan/start")
def start_chip_enrollment_scan(request: Request):
    global active_chip_enrollment_scan
    user = current_user(request)
    with chip_enrollment_scan_lock:
        if (
            active_chip_enrollment_scan
            and active_chip_enrollment_scan["expires_at"] <= time.time()
        ):
            active_chip_enrollment_scan = None
        if active_chip_enrollment_scan:
            raise HTTPException(
                status_code=409,
                detail="Another RFID enrollment scan is already in progress.",
            )

        challenge_id = secrets.token_urlsafe(24)
        active_chip_enrollment_scan = {
            "challenge_id": challenge_id,
            "user_id": user["id"],
            "expires_at": time.time() + 60,
            "chip_uid": None,
        }
    return {"challenge_id": challenge_id, "expires_in": 60}


@app.get("/auth/chip/enroll/scan/{challenge_id}")
def chip_enrollment_scan_status(challenge_id: str, request: Request):
    global active_chip_enrollment_scan
    user_id = current_user(request)["id"]
    with chip_enrollment_scan_lock:
        scan = active_chip_enrollment_scan
        if not scan or scan["challenge_id"] != challenge_id:
            raise HTTPException(status_code=404, detail="RFID enrollment scan not found.")
        if scan["expires_at"] <= time.time():
            active_chip_enrollment_scan = None
            raise HTTPException(status_code=410, detail="RFID enrollment scan expired.")
        if user_id != scan["user_id"]:
            raise HTTPException(status_code=404, detail="RFID enrollment scan not found.")
        if not scan["chip_uid"]:
            return {"status": "pending"}

        chip_uid = scan["chip_uid"]
        active_chip_enrollment_scan = None
    return {"status": "scanned", "chip_uid": chip_uid}


@app.post("/auth/chip/enroll/scan/report")
def report_chip_enrollment_scan(req: ChipRequest, request: Request):
    global active_chip_enrollment_scan
    require_valid_device_token(request)
    try:
        chip_uid = normalize_chip_uid(req.chip_uid).upper()
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    with chip_enrollment_scan_lock:
        scan = active_chip_enrollment_scan
        if not scan or scan["expires_at"] <= time.time() or scan["chip_uid"]:
            return {"status": "ignored"}
        scan["chip_uid"] = chip_uid
    return {"status": "scanned"}


@app.post("/auth/chip/verify")
def verify_user_chip(req: ChipRequest, request: Request):
    device_id = require_valid_device_token(request)
    try:
        chip_uid = normalize_chip_uid(req.chip_uid)
        user_id = verify_chip(chip_uid)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    if not user_id:
        raise HTTPException(status_code=401, detail="Chip is not enrolled.")

    previous_session = None
    with device_sessions_lock:
        previous_session = device_sessions.get(device_id)
    if previous_session and previous_session["chip_uid"] == chip_uid:
        clear_device_session(device_id, previous_session)
        return {"status": "signed_out"}

    user = {"id": user_id, "email": None, "name": "Student"}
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
            user["name"] = (
                metadata.get("full_name")
                or profile.get("email", "").split("@")[0]
                or "Student"
            )
        except httpx.HTTPError:
            logger.warning("Could not load Supabase profile for RFID user %s.", user_id)
    with device_sessions_lock:
        device_sessions[device_id] = {
            "user": user,
            "chip_uid": chip_uid,
            "last_activity_at": time.time(),
        }
    return {"status": "signed_in", "user_id": user_id, "name": user["name"]}

@app.post("/tts")
async def text_to_speech(req: TTSRequest, request: Request):
    request_id = _request_id(request.headers.get("x-request-id"))
    started_at = time.perf_counter()
    text = clean_for_speech(req.text)
    tts_engine: Optional[str] = None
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
    is_device_request = _has_device_identity(request)
    has_authorization = authorization.lower().startswith("bearer ")
    if (
        not has_authorization
        and not is_device_request
        and os.getenv("SUPABASE_URL")
        and os.getenv("SUPABASE_KEY")
    ):
        logger.error("voice_request id=%s step=authentication failed", request_id)
        _finish_http_voice_log(request_id, 0, "error", started_at)
        raise HTTPException(
            status_code=401,
            detail="A web access token or signed-in ESP32 session is required.",
        )
    try:
        user_id = current_user(request)["id"] if (
            has_authorization or is_device_request
        ) else "local-user"
    except HTTPException:
        logger.error("voice_request id=%s step=authentication failed", request_id)
        _finish_http_voice_log(request_id, 0, "error", started_at)
        raise
    try:
        settings = _get_audio_settings_for_user(user_id)
        tts_engine = _tts_engine_name(settings["tts_voice"])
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
        _finish_http_voice_log(
            request_id, elapsed_ms, "error", started_at, tts_engine
        )
        raise HTTPException(status_code=503, detail=str(error)) from error
    except ValueError as error:
        elapsed_ms = round((time.perf_counter() - started_at) * 1000)
        logger.error(
            "voice_request id=%s step=tts failed (%s)",
            request_id,
            type(error).__name__,
        )
        _finish_http_voice_log(
            request_id, elapsed_ms, "error", started_at, tts_engine
        )
        raise HTTPException(status_code=503, detail=str(error)) from error
    except Exception as error:
        elapsed_ms = round((time.perf_counter() - started_at) * 1000)
        logger.error(
            "voice_request id=%s step=tts failed (%s)",
            request_id,
            type(error).__name__,
        )
        _finish_http_voice_log(
            request_id, elapsed_ms, "error", started_at, tts_engine
        )
        raise HTTPException(status_code=500, detail="Speech synthesis failed; check backend logs.") from error

    tts_ms = round((time.perf_counter() - started_at) * 1000)
    _finish_http_voice_log(
        request_id, tts_ms, "completed", started_at, tts_engine
    )
    return Response(
        content=pcm_audio,
        media_type="audio/pcm",
        headers={
            "X-Audio-Sample-Rate": str(TTS_SAMPLE_RATE),
            "X-Request-Id": request_id,
        },
    )

def _more_items_text(count: int) -> str:
    spoken_counts = {
        1: "one", 2: "two", 3: "three", 4: "four", 5: "five",
        6: "six", 7: "seven", 8: "eight", 9: "nine", 10: "ten",
    }
    count_text = spoken_counts.get(count, str(count))
    verb = "is" if count == 1 else "are"
    pronoun = "it" if count == 1 else "them"
    return f" There {verb} {count_text} more. Would you like to hear {pronoun}?"


def _format_tool_result(
    tool_name: str,
    arguments: dict[str, Any],
    result: Any,
    user_id: Optional[str] = None,
) -> str:
    if tool_name == "create_task":
        title = result["title"]
        due_date = format_calendar_date(result.get("due_date"))
        due_text = f" due {due_date}" if due_date else ""
        return f"I added {title}{due_text} under {result['subject']}."
    if tool_name == "complete_task":
        return f"I marked {result.get('title', 'that task')} as done."
    if tool_name == "delete_task":
        return "I deleted that task."
    if tool_name == "save_voice_note":
        return "I saved that voice note. You can open Voice Notes in the web app."
    if tool_name == "get_voice_notes":
        if not result:
            return "I couldn't find any voice notes matching that request."
        notes = [
            str(note.get("transcript") or "").strip()[:180]
            for note in result[:3]
            if str(note.get("transcript") or "").strip()
        ]
        more = f" I found {len(result)} matching notes." if len(result) > len(notes) else ""
        return "Your matching voice notes are: " + "; ".join(notes) + "." + more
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
    if tool_name == "get_progress_summary":
        scope = result["scope"]
        if scope == "level":
            return f"You are Level {result['level']}."
        if scope == "xp":
            return f"You have {result['xp']} XP, and need {result['xp_to_next_level']} more to reach the next level."
        if scope == "streak":
            return f"Your study streak is {result['streak']} days."
        if scope == "quests":
            quests = result["quests"]
            if not quests:
                return "You don't have any active quests right now."
            return "Your current quests are " + "; ".join(
                f"{quest['title']}, {quest['progress']} of {quest['target']}"
                for quest in quests[:3]
            ) + "."
        achievements = result["achievements"]
        return (
            "You've unlocked " + ", ".join(achievements[:3]) + "."
            if achievements else "You haven't unlocked any achievements yet."
        )
    if tool_name == "create_reminder":
        raw_remind_at = result.get("remind_at")
        remind_at = (
            mcp_module.format_calendar_datetime(raw_remind_at)
            if raw_remind_at and ("T" in raw_remind_at or " " in raw_remind_at)
            else format_calendar_date(raw_remind_at)
        )
        return f"I created a reminder for {result['title']}" + (f" on {remind_at}." if remind_at else ".")
    if tool_name == "complete_reminder":
        return f"I marked {result.get('title', 'that reminder')} as done."
    if tool_name == "delete_reminder":
        return f"I deleted {result.get('title', 'that reminder')}."
    if tool_name in {"get_tasks", "get_schedule"}:
        items = result if isinstance(result, list) else []
        if not items:
            return "You don't have any reminders right now." if tool_name == "get_schedule" else "You don't have any tasks right now."
        if user_id:
            last_list_context[user_id] = {
                "kind": "reminder" if tool_name == "get_schedule" else "task",
                "items": items,
                "offset": min(3, len(items)),
                "tool": tool_name,
                "arguments": dict(arguments),
                "awaiting_continue": len(items) > 3,
            }
        if tool_name == "get_schedule":
            completed_listing = arguments.get("status") == "completed"
            labels = []
            for item in items[:3]:
                title = str(item.get("title") or "Untitled reminder")
                remind_at = (
                    None if completed_listing
                    else mcp_module.format_calendar_datetime(item.get("remind_at"))
                )
                labels.append(f"{title}, {remind_at}" if remind_at else title)
            more = _more_items_text(len(items) - len(labels)) if len(items) > len(labels) else ""
            prefix = "Your completed reminders are " if completed_listing else "Your reminders are "
            return prefix + "; ".join(labels) + "." + more
        completed_listing = arguments.get("status") == "completed"
        labels = [
            f"{item.get('title', 'Untitled task')}"
            + (
                ""
                if completed_listing
                else (
                    f", due {format_calendar_date(str(item['due_date'])[:10])}"
                    if item.get("due_date") else ""
                )
            )
            for item in items[:3]
        ]
        more = _more_items_text(len(items) - len(labels)) if len(items) > len(labels) else ""
        prefix = "Your completed tasks are " if completed_listing else "Your tasks are "
        return prefix + "; ".join(labels) + "." + more
    if tool_name == "search_reminders":
        if not result:
            filters = []
            if arguments.get("query"):
                filters.append(f"about {arguments['query']}")
            if arguments.get("date_from") and arguments.get("date_to") == arguments.get("date_from"):
                filters.append(f"for {mcp_module.format_calendar_datetime(arguments['date_from'])}")
            elif arguments.get("date_from") or arguments.get("date_to"):
                filters.append("in that date range")
            status = arguments.get("status")
            if status and status not in {"all", "pending"}:
                filters.append(f"that are {status}")
            qualifier = " " + " ".join(filters) if filters else ""
            return f"I couldn't find any reminders{qualifier}."
        if user_id:
            last_list_context[user_id] = {
                "kind": "reminder",
                "items": result,
                "offset": min(3, len(result)),
                "tool": tool_name,
                "arguments": dict(arguments),
                "awaiting_continue": len(result) > 3,
            }
        labels = []
        completed_listing = arguments.get("status") == "completed"
        date_already_mentioned = bool(
            arguments.get("date_from")
            and arguments.get("date_from") == arguments.get("date_to")
        )
        for item in result[:3]:
            title = str(item.get("title") or "Untitled reminder")
            remind_at = (
                None if completed_listing
                else mcp_module.format_calendar_datetime(item.get("remind_at"))
            )
            if date_already_mentioned and remind_at:
                remind_at = remind_at.split(" at ", 1)[1] if " at " in remind_at else None
            labels.append(f"{title}, {remind_at}" if remind_at else title)
        more = _more_items_text(len(result) - len(labels)) if len(result) > len(labels) else ""
        prefix = "Your completed reminders are " if completed_listing else "Your reminders are "
        return prefix + "; ".join(labels) + "." + more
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

        if user_id:
            last_list_context[user_id] = {
                "kind": "task",
                "items": result,
                "offset": min(3, len(result)),
                "tool": tool_name,
                "arguments": dict(arguments),
                "awaiting_continue": len(result) > 3,
            }
        labels = []
        status_labels = {
            "pending": "to do",
            "in_progress": "in progress",
            "completed": "completed",
        }
        for task in result[:3]:
            details = []
            completed_listing = arguments.get("status") == "completed"
            if completed_listing:
                labels.append(str(task.get("title", "Untitled task")))
                continue
            if arguments.get("priority"):
                details.append(f"{task.get('priority', 'medium')} priority")
            if arguments.get("status"):
                details.append(
                    status_labels.get(
                        str(task.get("status", "pending")).casefold(),
                        str(task.get("status", "pending")).replace("_", " "),
                    )
                )
            elif str(task.get("status", "pending")).casefold() != "pending":
                details.append(
                    status_labels.get(
                        str(task.get("status")).casefold(),
                        str(task.get("status")).replace("_", " "),
                    )
                )
            if arguments.get("overdue"):
                details.append("overdue")
            due_date_was_requested = bool(
                arguments.get("due_date")
                or (
                    arguments.get("due_date_from")
                    and arguments.get("due_date_from") == arguments.get("due_date_to")
                )
            )
            if task.get("due_date") and not due_date_was_requested:
                details.append(f"due {format_calendar_date(str(task['due_date'])[:10])}")
            labels.append(
                f"{task.get('title', 'Untitled task')}"
                + (f", {', '.join(details)}" if details else "")
            )
        more = _more_items_text(len(result) - len(labels)) if len(result) > len(labels) else ""
        prefix = (
            "Your completed tasks are "
            if arguments.get("status") == "completed"
            else "Your tasks are "
        )
        return prefix + "; ".join(labels) + "." + more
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
        subject_text = f" for {result['subject']}" if result.get("subject") else ""
        return (
            f"You studied {result['total_minutes']} minutes across "
            f"{result['session_count']} completed sessions {period_names[result['period']]}{subject_text}."
        )
    if tool_name == "get_task_stats":
        period_names = {"today": "today", "week": "this week", "all_time": "in total"}
        subject_text = f" for {result['subject']}" if result.get("subject") else ""
        if arguments.get("overdue_only"):
            return f"You have {result['total']} overdue tasks{subject_text}."
        status = arguments.get("status")
        if status:
            status_label = {"pending": "to-do", "in_progress": "in-progress"}.get(status, status)
            return f"You have {result['total']} {status_label} tasks{subject_text} {period_names[result['period']]}."
        return (
            f"{result['total']} tasks{subject_text} {period_names[result['period']]}; "
            f"{result['completed']} completed, {result['active']} active, and "
            f"{result['overdue']} overdue."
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


def _make_tool_response(
    tool_name: str,
    arguments: dict[str, Any],
    result: Any,
    user_id: str,
) -> dict[str, Any]:
    reply = clean_for_speech(_format_tool_result(tool_name, arguments, result, user_id))
    if tool_name not in {"get_tasks", "get_schedule", "search_tasks", "search_reminders"}:
        last_list_context.pop(user_id, None)
    return {
        "status": "action_completed",
        "answer": reply,
        "tool": tool_name,
        "action": {"tool": tool_name, "result": result},
    }


def _analytics_scopes(text: str, *, pending: bool = False) -> list[str]:
    normalized = " ".join(text.casefold().split()).strip(".,;:!? ")
    if not normalized:
        return []
    tokens = set(re.findall(r"[a-z]+", normalized))
    if not pending and tokens & {
        "create", "add", "mark", "complete", "delete", "finish", "remind",
        "due", "tomorrow", "yesterday", "today", "under",
    }:
        return []
    categories = {
        "study_time": {"study", "time", "minutes"},
        "tasks": {"task", "tasks"},
        "xp": {"xp", "experience"},
        "streak": {"streak", "streaks"},
        "quests": {"quest", "quests"},
    }
    matches = [
        scope for scope, words in categories.items()
        if tokens & words
    ]
    if "all" in tokens and (pending or tokens & {"stats", "statistics", "analytics"}):
        return list(categories)
    if not matches:
        return []
    allowed = {
        "study", "time", "minutes", "task", "tasks", "xp", "experience",
        "streak", "streaks", "quest", "quests", "and", "all", "stats",
        "statistics", "analytics", "my", "i", "mean", "the", "please",
        "show", "what", "are", "is", "would", "like", "to", "review",
        "or", "of",
    }
    if pending and not tokens.issubset(allowed):
        return []
    if not pending and len(matches) < 2 and not tokens & {"stats", "statistics", "analytics"}:
        return []
    return matches


def _analytics_response(
    text: str,
    user_id: str,
    source: str,
    *,
    pending: bool = False,
) -> Optional[dict[str, Any]]:
    scopes = _analytics_scopes(text, pending=pending)
    if not scopes:
        return None
    details: dict[str, Any] = {}
    for scope in scopes:
        if scope == "study_time":
            tool_name, arguments = "get_study_stats", {"period": "all_time"}
        elif scope == "tasks":
            tool_name, arguments = "get_task_stats", {"period": "all_time"}
        elif scope in {"xp", "streak", "quests"}:
            tool_name, arguments = "get_progress_summary", {"scope": scope}
        else:
            continue
        response = _handle_tool_call(tool_name, arguments, user_id, source)
        if response["status"] != "action_completed":
            return response
        details[scope] = response["action"]["result"]
    parts = []
    if "study_time" in details:
        parts.append(f"You studied {details['study_time']['total_minutes']} minutes in total")
    if "tasks" in details:
        task_stats = details["tasks"]
        parts.append(
            f"you have {task_stats['total']} tasks, with {task_stats['completed']} completed, "
            f"{task_stats['active']} active, and {task_stats['overdue']} overdue"
        )
    if "xp" in details:
        parts.append(f"you have {details['xp']['xp']} XP")
    if "streak" in details:
        parts.append(f"your study streak is {details['streak']['streak']} days")
    if "quests" in details:
        quests = details["quests"]["quests"]
        quest_text = "; ".join(
            f"{quest['title']}, {quest['progress']} of {quest['target']}"
            for quest in quests[:3]
        )
        parts.append(
            f"your current quests are {quest_text}"
            if quest_text else "you have no active quests"
        )
    answer = "; ".join(parts)
    if answer:
        answer = answer[0].upper() + answer[1:] + "."
    return {
        "status": "action_completed",
        "answer": clean_for_speech(answer),
        "tool": "analytics",
    }


def _handle_tool_call(
    tool_name: str,
    arguments: dict[str, Any],
    user_id: str,
    source: str,
    confirm_delete: bool = False,
    confirm_delete_reminder: bool = False,
) -> dict[str, Any]:
    if tool_name in {"delete_task", "delete_reminder"}:
        last_list_context.pop(user_id, None)
    try:
        result = call_tool(
            tool_name,
            arguments,
            user_id,
            confirm_delete=confirm_delete,
            confirm_delete_reminder=confirm_delete_reminder,
            source=source,
            strict_subject=True,
        )
        return _make_tool_response(tool_name, arguments, result, user_id)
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
    except mcp_module.DeleteReminderConfirmationRequired as error:
        reminder = error.reminder
        pending_reminder_actions[user_id] = {
            "mode": "confirm",
            "action": "delete_reminder",
            "reminder_id": reminder["id"],
            "title": reminder.get("title", "this reminder"),
        }
        return {
            "status": "needs_confirmation",
            "answer": f"Are you sure you want to delete {reminder.get('title', 'this reminder')}? Please say yes or no.",
            "tool": tool_name,
        }
    except mcp_module.AmbiguousReminderError as error:
        pending_reminder_actions[user_id] = {
            "mode": "choose",
            "action": tool_name,
            "reminder_ids": [reminder["id"] for reminder in error.candidates],
        }
        labels = ", ".join(
            reminder.get("title", "Untitled reminder")
            for reminder in error.candidates[:4]
        )
        return {
            "status": "needs_clarification",
            "answer": f"I found more than one matching reminder: {labels}. Which one do you mean?",
            "tool": tool_name,
        }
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


def _run_reminder_action(
    action: str,
    reminder: dict[str, Any],
    user_id: str,
    source: str,
    *,
    confirm_delete: bool = False,
) -> dict[str, Any]:
    return _handle_tool_call(
        action,
        {"reminder_id": reminder["id"]},
        user_id,
        source,
        confirm_delete_reminder=confirm_delete,
    )


def _resolve_reminder_action(
    action: str,
    target: str,
    user_id: str,
    source: str,
    *,
    prompt_if_missing: bool = True,
) -> dict[str, Any]:
    if not target:
        if not prompt_if_missing:
            return {
                "status": "error",
                "answer": (
                    "I couldn't find that reminder. Check its title or manage reminders in the web app."
                ),
                "tool": action,
            }
        pending_reminder_actions[user_id] = {"mode": "target", "action": action}
        action_text = "mark as done" if action == "complete_reminder" else "delete"
        return {
            "status": "needs_clarification",
            "answer": f"Which reminder should I {action_text}? Tell me its title.",
            "tool": action,
        }
    candidates = mcp_module.resolve_reminder_candidates(
        target,
        user_id,
        pending_only=action == "complete_reminder",
    )
    if len(candidates) == 1:
        return _run_reminder_action(action, candidates[0], user_id, source)
    if len(candidates) > 1:
        pending_reminder_actions[user_id] = {
            "mode": "choose",
            "action": action,
            "reminder_ids": [reminder["id"] for reminder in candidates],
        }
        labels = ", ".join(
            reminder.get("title", "Untitled reminder")
            for reminder in candidates[:4]
        )
        return {
            "status": "needs_clarification",
            "answer": f"I found more than one matching reminder: {labels}. Which one do you mean?",
            "tool": action,
        }
    if not prompt_if_missing:
        return {
            "status": "error",
            "answer": (
                "I couldn't find that reminder. Check its title or manage reminders in the web app."
            ),
            "tool": action,
        }
    pending_reminder_actions[user_id] = {"mode": "target", "action": action}
    return {
        "status": "needs_clarification",
        "answer": "I couldn't find that reminder. Tell me its title, or say cancel.",
        "tool": action,
    }


def _context_items_for_user(user_id: str) -> list[dict[str, Any]]:
    context = last_list_context.get(user_id)
    if not context or context.get("kind") != "task":
        return []
    items = context.get("items", [])
    page_end = min(int(context.get("offset", 3)), len(items))
    page_start = max(0, page_end - 3)
    context["shown_start"] = page_start
    return items[page_start:page_end]


def _task_from_recent_list(user_id: str, selection: str) -> Optional[dict[str, Any]]:
    items = _context_items_for_user(user_id)
    normalized = " ".join(selection.casefold().split()).strip(".,!? ")
    if normalized in {"first", "the first one", "number one", "one"}:
        return items[0] if items else None
    if normalized in {"second", "the second one", "number two", "two"}:
        return items[1] if len(items) > 1 else None
    if normalized in {"third", "the third one", "number three", "three"}:
        return items[2] if len(items) > 2 else None
    if normalized in {"it", "that", "this", "that one", "this one"} and len(items) == 1:
        return items[0]
    return None


def _reminder_items_for_user(user_id: str) -> list[dict[str, Any]]:
    context = last_list_context.get(user_id)
    if not context or context.get("kind") != "reminder":
        return []
    items = context.get("items", [])
    page_end = min(int(context.get("offset", 3)), len(items))
    page_start = max(0, page_end - 3)
    context["shown_start"] = page_start
    return items[page_start:page_end]


def _reminder_from_recent_list(user_id: str, selection: str) -> Optional[dict[str, Any]]:
    items = _reminder_items_for_user(user_id)
    normalized = " ".join(selection.casefold().split()).strip(".,!? ")
    if normalized in {"first", "the first one", "number one", "one"}:
        return items[0] if items else None
    if normalized in {"second", "the second one", "number two", "two"}:
        return items[1] if len(items) > 1 else None
    if normalized in {"third", "the third one", "number three", "three"}:
        return items[2] if len(items) > 2 else None
    if normalized in {"it", "that", "this", "that one", "this one"} and len(items) == 1:
        return items[0]
    matches = [
        item for item in items
        if str(item.get("title") or "").strip().casefold() == normalized
    ]
    if len(matches) == 1:
        return matches[0]
    return None


def _same_title_task_and_reminder(
    title: str,
    user_id: str,
    *,
    pending_only: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    normalized_title = title.strip().casefold()
    if not normalized_title:
        return [], []
    tasks = [
        item for item in mcp_module.get_tasks(user_id)
        if str(item.get("title") or "").strip().casefold() == normalized_title
        and str(item.get("status", "pending")).casefold() not in {"completed", "done"}
    ]
    reminders = [
        item for item in mcp_module.resolve_reminder_candidates(
            title,
            user_id,
            pending_only=pending_only,
        )
        if str(item.get("title") or "").strip().casefold() == normalized_title
    ]
    return tasks, reminders


def _parse_recent_reminder_action(text: str) -> Optional[tuple[str, str]]:
    cleaned = text.strip().strip(".,;:!? ").casefold()
    patterns = (
        (
            "complete_reminder",
            r"^(?:mark|complete|finish|check\s+off)\s+"
            r"(?P<target>it|that|this|the\s+first\s+one|the\s+second\s+one|the\s+third\s+one)"
            r"(?:\s+(?:as\s+)?(?:done|complete(?:d)?))?$",
        ),
        (
            "delete_reminder",
            r"^(?:delete|remove|cancel)\s+"
            r"(?P<target>it|that|this|the\s+first\s+one|the\s+second\s+one|the\s+third\s+one)$",
        ),
    )
    for action, pattern in patterns:
        match = re.fullmatch(pattern, cleaned, flags=re.IGNORECASE)
        if match:
            return action, match.group("target")
    return None


def _is_new_request_while_choosing_item(text: str, user_id: str) -> bool:
    command = mcp_module.interpret_command(text)
    if command and command[0] not in {"complete_reminder", "delete_reminder"}:
        return True
    if (
        mcp_module.parse_task_search_request(text)
        or mcp_module.parse_reminder_search_request(text)
        or mcp_module.is_general_analytics_request(text)
        or _analytics_scopes(
            text,
            pending=user_id in pending_analytics_questions,
        )
    ):
        return True
    if _parse_voice_note_request(text)[0]:
        return True
    normalized = " ".join(text.casefold().split())
    return bool(re.match(
        r"^(?:what|who|where|when|why|how|tell me|show me|start|begin|pause|resume|stop|"
        r"create|add|delete|mark|complete|finish|list|search|find|i want|i need|can you|could you)\b",
        normalized,
    ))


async def route_conversation_message(
    text: str,
    user_id: str,
    session_id: str,
    source: str = "web",
    on_ai_text: Optional[Callable[[str], Awaitable[None]]] = None,
    timings: Optional[dict[str, int]] = None,
    pomodoro_context: Optional[PomodoroContextRequest] = None,
) -> dict[str, Any]:
    normalized_text = " ".join(text.casefold().split()).strip(".,;:!? ")
    asks_pomodoro_count = (
        re.search(r"\bhow many\b", normalized_text) is not None
        and re.search(r"\bpomodoros?\b", normalized_text) is not None
        and re.search(r"\bhow many\s+(?:focus\s+)?(?:minutes?|hours?|breaks?)\b", normalized_text) is None
    )
    if asks_pomodoro_count:
        if pomodoro_context and pomodoro_context.current_index < pomodoro_context.count:
            answer = (
                f"Your current Pomodoro sequence has {pomodoro_context.count} sessions total. "
            )
            if pomodoro_context.phase == "break":
                answer += (
                    f"You are on the break after focus {pomodoro_context.current_index + 1} "
                    f"of {pomodoro_context.count}."
                )
            else:
                answer += (
                    f"You are on focus {pomodoro_context.current_index + 1} "
                    f"of {pomodoro_context.count}."
                )
        else:
            answer = "There is no active Pomodoro sequence for me to check right now."
        _remember_turn(session_id, user_id, text, answer)
        return {"status": "answered", "answer": answer}

    pending_type_choice = pending_item_type_choices.get(user_id)
    if pending_type_choice:
        if normalized_text in {"cancel", "never mind", "nevermind"}:
            pending_item_type_choices.pop(user_id, None)
            return {"status": "cancelled", "answer": "Okay, I won't change anything."}
        selected_type = normalized_text.strip(".,!? ")
        if selected_type in {"task", "the task"}:
            pending_item_type_choices.pop(user_id, None)
            response = _handle_tool_call(
                pending_type_choice["task_action"],
                {"task_id": pending_type_choice["task_id"]},
                user_id,
                source,
            )
            _remember_turn(session_id, user_id, text, response["answer"])
            return response
        if selected_type in {"reminder", "the reminder"}:
            pending_item_type_choices.pop(user_id, None)
            response = _run_reminder_action(
                pending_type_choice["reminder_action"],
                {"id": pending_type_choice["reminder_id"]},
                user_id,
                source,
            )
            _remember_turn(session_id, user_id, text, response["answer"])
            return response
        pending_item_type_choices.pop(user_id, None)

    list_context = last_list_context.get(user_id)
    continue_phrases = {
        "continue", "more", "give them to me", "give me the rest",
        "tell me the rest", "what are the rest", "show the rest",
    }
    affirmative_continue = normalized_text in {
        "yes", "yeah", "yep", "sure", "okay", "ok", "go ahead",
    }
    if list_context and (
        normalized_text in continue_phrases
        or (
            affirmative_continue
            and list_context.get("awaiting_continue")
        )
    ):
        items = list_context.get("items", [])
        start = int(list_context.get("offset", 0))
        page = items[start:start + 3]
        if not page:
            last_list_context.pop(user_id, None)
            return {"status": "answered", "answer": "That's everything I found."}
        list_context["offset"] = start + len(page)
        tool_name = str(
            list_context.get("tool")
            or ("get_tasks" if list_context["kind"] == "task" else "search_reminders")
        )
        answer = _format_tool_result(
            tool_name,
            list_context.get("arguments", {}),
            page,
        )
        if list_context["offset"] < len(items):
            list_context["awaiting_continue"] = True
            answer += _more_items_text(len(items) - list_context["offset"])
        else:
            last_list_context.pop(user_id, None)
        response = {"status": "action_completed", "answer": clean_for_speech(answer), "tool": tool_name}
        _remember_turn(session_id, user_id, text, response["answer"])
        return response
    if list_context and (
        mcp_module.parse_task_completion_request(text) is None
        and mcp_module.parse_task_delete_request(text) is None
        and _parse_recent_reminder_action(text) is None
        and mcp_module.parse_reminder_action_request(text) is None
    ):
        last_list_context.pop(user_id, None)

    pending_reminder = pending_reminder_actions.get(user_id)
    if (
        pending_reminder
        and pending_reminder.get("mode") == "target"
        and _is_new_request_while_choosing_item(text, user_id)
    ):
        pending_reminder_actions.pop(user_id, None)
        pending_reminder = None
    if pending_reminder:
        mode = pending_reminder.get("mode")
        if mode == "confirm":
            confirmation = _confirmation_value(text)
            if confirmation is not None:
                pending_reminder_actions.pop(user_id, None)
                if not confirmation:
                    return {"status": "cancelled", "answer": "Okay, I kept the reminder."}
                return _handle_tool_call(
                    "delete_reminder",
                    {"reminder_id": pending_reminder["reminder_id"]},
                    user_id,
                    source,
                    confirm_delete_reminder=True,
                )
            pending_reminder_actions.pop(user_id, None)
        elif mode == "target":
            normalized = text.strip().casefold().strip(".,!? ")
            if normalized in {"cancel", "never mind", "nevermind", "no"}:
                pending_reminder_actions.pop(user_id, None)
                return {"status": "cancelled", "answer": "Okay, I won't change a reminder."}
            target = text.strip()
            parsed_action = mcp_module.parse_reminder_action_request(text)
            action = pending_reminder["action"]
            if parsed_action and parsed_action[1]:
                action, target = parsed_action
            pending_reminder_actions.pop(user_id, None)
            return _resolve_reminder_action(
                action,
                target,
                user_id,
                source,
                prompt_if_missing=False,
            )
        elif mode == "choose":
            normalized = text.strip().casefold().strip(".,!? ")
            if normalized in {"cancel", "never mind", "nevermind", "no"}:
                pending_reminder_actions.pop(user_id, None)
                return {"status": "cancelled", "answer": "Okay, I won't change a reminder."}
            candidates = [
                reminder
                for reminder in mcp_module.resolve_reminder_candidates(text, user_id)
                if reminder["id"] in pending_reminder["reminder_ids"]
            ]
            if normalized in {"first", "the first one", "number one", "one"}:
                candidates = mcp_module.resolve_reminder_candidates(
                    pending_reminder["reminder_ids"][0],
                    user_id,
                )
            elif normalized in {"second", "the second one", "number two", "two"} and len(pending_reminder["reminder_ids"]) > 1:
                candidates = mcp_module.resolve_reminder_candidates(
                    pending_reminder["reminder_ids"][1],
                    user_id,
                )
            if len(candidates) == 1:
                pending_reminder_actions.pop(user_id, None)
                return _run_reminder_action(
                    pending_reminder["action"],
                    candidates[0],
                    user_id,
                    source,
                )
            if candidates:
                labels = ", ".join(item.get("title", "Untitled reminder") for item in candidates[:4])
                return {
                    "status": "needs_clarification",
                    "answer": f"That still matches more than one reminder: {labels}. Please be more specific.",
                    "tool": pending_reminder["action"],
                }
            pending_reminder_actions.pop(user_id, None)

    pending = pending_task_deletions.get(user_id)
    if (
        pending
        and pending.get("mode") == "target"
        and _is_new_request_while_choosing_item(text, user_id)
    ):
        pending_task_deletions.pop(user_id, None)
        pending = None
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
        pending_task_deletions.pop(user_id, None)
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
            "status": "error",
            "answer": "I couldn't find that task. Check its title or manage tasks in the web app.",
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

    pending_completion = pending_task_completions.get(user_id)
    if pending_completion:
        normalized = normalized_text
        if normalized in {"cancel", "never mind", "nevermind", "no"}:
            pending_task_completions.pop(user_id, None)
            return {"status": "cancelled", "answer": "Okay, I left the task unchanged."}
        candidates = [
            task for task in resolve_task_candidates(text, user_id)
            if task["id"] in pending_completion["task_ids"]
        ]
        if normalized in {"first", "the first one", "number one", "one"}:
            candidates = resolve_task_candidates(pending_completion["task_ids"][0], user_id)
        elif normalized in {"second", "the second one", "number two", "two"} and len(pending_completion["task_ids"]) > 1:
            candidates = resolve_task_candidates(pending_completion["task_ids"][1], user_id)
        if len(candidates) == 1:
            pending_task_completions.pop(user_id, None)
            response = _handle_tool_call(
                "complete_task",
                {"task_id": candidates[0]["id"]},
                user_id,
                source,
            )
            _remember_turn(session_id, user_id, text, response["answer"])
            return response
        labels = ", ".join(
            item.get("title", "Untitled task")
            for item in pending_completion.get("candidates", [])[:3]
        )
        return {
            "status": "needs_clarification",
            "answer": f"Which task should I mark as done: {labels}?",
            "tool": "complete_task",
        }

    reminder_action = mcp_module.parse_reminder_action_request(text)
    if reminder_action is not None:
        action, target = reminder_action
        response = _resolve_reminder_action(action, target, user_id, source)
        _remember_turn(session_id, user_id, text, response["answer"])
        return response

    recent_reminder_action = _parse_recent_reminder_action(text)
    if recent_reminder_action is not None:
        action, selection = recent_reminder_action
        selected = _reminder_from_recent_list(user_id, selection)
        if selected:
            response = _run_reminder_action(action, selected, user_id, source)
            _remember_turn(session_id, user_id, text, response["answer"])
            return response
        candidates = _reminder_items_for_user(user_id)
        if candidates:
            pending_reminder_actions[user_id] = {
                "mode": "choose",
                "action": action,
                "reminder_ids": [item["id"] for item in candidates],
            }
            labels = ", ".join(item.get("title", "Untitled reminder") for item in candidates)
            action_text = "mark as done" if action == "complete_reminder" else "delete"
            response = {
                "status": "needs_clarification",
                "answer": f"Which reminder should I {action_text}: {labels}?",
                "tool": action,
            }
            _remember_turn(session_id, user_id, text, response["answer"])
            return response
        return _resolve_reminder_action(action, "", user_id, source)

    completion_target = mcp_module.parse_task_completion_request(text)
    if completion_target is not None:
        selected_task = _task_from_recent_list(user_id, completion_target)
        if (
            last_list_context.get(user_id, {}).get("kind") == "reminder"
            and not re.search(r"\btask\b", text, flags=re.IGNORECASE)
            and completion_target.casefold() not in {
                "it", "that", "this", "that one", "this one",
                "them", "those", "the first one", "the second one",
            }
        ):
            selected_reminder = _reminder_from_recent_list(user_id, completion_target)
            if selected_reminder:
                response = _run_reminder_action(
                    "complete_reminder",
                    selected_reminder,
                    user_id,
                    source,
                )
                _remember_turn(session_id, user_id, text, response["answer"])
                return response

        if (
            not re.search(r"\b(?:task|reminder)\b", text, flags=re.IGNORECASE)
            and not selected_task
        ):
            matching_tasks, matching_reminders = _same_title_task_and_reminder(
                completion_target,
                user_id,
                pending_only=True,
            )
            if len(matching_tasks) == 1 and len(matching_reminders) == 1:
                task = matching_tasks[0]
                reminder = matching_reminders[0]
                pending_item_type_choices[user_id] = {
                    "task_action": "complete_task",
                    "task_id": task["id"],
                    "reminder_action": "complete_reminder",
                    "reminder_id": reminder["id"],
                }
                response = {
                    "status": "needs_clarification",
                    "answer": (
                        f"I found both a task and a reminder called {task['title']}. "
                        "Do you mean the task or the reminder?"
                    ),
                    "tool": "complete_task",
                }
                _remember_turn(session_id, user_id, text, response["answer"])
                return response
            if not matching_tasks and matching_reminders:
                response = _resolve_reminder_action(
                    "complete_reminder",
                    completion_target,
                    user_id,
                    source,
                )
                _remember_turn(session_id, user_id, text, response["answer"])
                return response

        if selected_task:
            completion_target = str(selected_task["id"])
        elif completion_target.casefold() in {
            "", "it", "that", "this", "that one", "this one",
            "them", "those", "the first one", "the second one",
        }:
            candidates = _context_items_for_user(user_id)
            if candidates:
                pending_task_completions[user_id] = {
                    "task_ids": [item["id"] for item in candidates],
                    "candidates": candidates,
                }
                titles = ", ".join(item.get("title", "Untitled task") for item in candidates)
                response = {
                    "status": "needs_clarification",
                    "answer": f"Which task should I mark as done: {titles}?",
                    "tool": "complete_task",
                }
                _remember_turn(session_id, user_id, text, response["answer"])
                return response
            return {
                "status": "needs_clarification",
                "answer": "Which task should I mark as done? Tell me its title.",
                "tool": "complete_task",
            }
        response = _handle_tool_call(
            "complete_task",
            {"task_id": completion_target},
            user_id,
            source,
        )
        _remember_turn(session_id, user_id, text, response["answer"])
        return response

    if user_id in pending_analytics_questions:
        response = _analytics_response(text, user_id, source, pending=True)
        if response:
            pending_analytics_questions.discard(user_id)
            _remember_turn(session_id, user_id, text, response["answer"])
            return response
        pending_analytics_questions.discard(user_id)

    combined_analytics = _analytics_response(text, user_id, source)
    if combined_analytics:
        _remember_turn(session_id, user_id, text, combined_analytics["answer"])
        return combined_analytics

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
    if source == "device" and study_command and study_command[0] in DEVICE_DISABLED_TIMER_TOOLS:
        return {
            "status": "answered",
            "answer": "Study timer controls are available in the web app.",
        }

    pending_study = pending_study_sessions.get(user_id)
    if pending_study and source != "device":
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
                    **({"pomodoro": True} if pending_study.get("pomodoro") else {}),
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
            pending = {"duration_minutes": duration_minutes}
            if arguments.get("pomodoro"):
                pending["pomodoro"] = True
            pending_study_sessions[user_id] = pending
            response = _study_subject_clarification(user_id, duration_minutes)
            _remember_turn(session_id, user_id, text, response["answer"])
            return response
        pending_study_sessions.pop(user_id, None)
        response = _handle_tool_call(tool_name, arguments, user_id, source)
        _remember_turn(session_id, user_id, text, response["answer"])
        return response

    delete_target = mcp_module.parse_task_delete_request(text)
    if delete_target is not None:
        selected = _task_from_recent_list(user_id, delete_target)
        if selected:
            delete_target = str(selected["id"])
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

    if mcp_module.is_general_analytics_request(text):
        pending_analytics_questions.add(user_id)
        return {
            "status": "needs_clarification",
            "answer": "Which would you like to review: study time, tasks, XP, streaks, or quests?",
        }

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
            "Use get_progress_summary for only the explicitly requested level, XP, streak, quests, or achievements. "
            "Use get_user_overview only when the user explicitly asks for a full profile or complete overview. "
            "For broad analytics or progress requests, ask whether they mean study time, tasks, XP, streaks, or quests. "
            "Use get_study_stats only for study time and get_task_stats only for task counts; apply any requested period or subject filter. "
            "Use search_tasks when the user filters tasks by subject, title or notes text, due-date range, overdue status, priority, or task status; "
            "never list all tasks when a filter was requested. "
            "Use get_top_priority_task when asked what task matters most or what to work on first. "
            "Use get_voice_notes to search saved voice notes by requested words or date. "
            "Use get_schedule for an ordinary upcoming-reminders list and search_reminders for title, date, or status filters; "
            "use status all only when all reminders are explicitly requested. "
            "Default task lists to unfinished tasks and reminder lists to upcoming items. "
            "Keep spoken lists to three items, then offer to continue. "
            "When the user asks for multiple analytics scopes, call each relevant statistics tool and combine the results. "
            "Mark only one uniquely matched reminder as done. Always confirm with the user before deleting a reminder. "
            "Use human-readable local dates and times, and do not read timezone offsets or raw timestamp strings aloud. "
            "Save voice-note text only after an explicit save request. "
            "If you cannot complete a request with an available tool, say so plainly and direct the user to the web app. Never claim an action succeeded unless its tool succeeded, and do not say the AI is unavailable. "
            "If a task search matches multiple tasks, ask which one. Never delete until the user confirms in a later turn."
        )
        if pomodoro_context and pomodoro_context.current_index < pomodoro_context.count:
            phase = (
                f"the break after focus {pomodoro_context.current_index + 1}"
                if pomodoro_context.phase == "break"
                else f"focus {pomodoro_context.current_index + 1}"
            )
            instructions += (
                f" Current Pomodoro sequence context for this signed-in user: "
                f"{pomodoro_context.count} sessions total; currently on {phase} of "
                f"{pomodoro_context.count}. Treat these values as authoritative for questions "
                "about the active Pomodoro sequence, overriding older conversation history."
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
            "tools": [
                tool
                for tool in OPENAI_TOOL_DEFINITIONS
                if source != "device"
                or tool["function"]["name"] not in DEVICE_DISABLED_TIMER_TOOLS
            ],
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
                if (
                    tool_name == "start_study_session"
                    and re.search(r"\bpomodoro\b", text, flags=re.IGNORECASE)
                ):
                    arguments["pomodoro"] = True
                    arguments.setdefault("duration_minutes", 25)
                if source == "device" and tool_name in DEVICE_DISABLED_TIMER_TOOLS:
                    return {
                        "status": "answered",
                        "answer": "Study timer controls are available in the web app.",
                    }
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
            "answer": "I can't complete that request here. Please use the Kasarita web app to do it.",
        }
    return {
        "status": "error",
        "answer": "I couldn't complete that request here. Please use the Kasarita web app to do it.",
    }


def _authenticated_websocket_user(websocket: WebSocket) -> dict[str, Any]:
    if _has_device_identity(websocket):
        return current_user(websocket)

    authorization = websocket.headers.get("authorization", "")
    if not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Authentication is required.")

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
    transcript: Optional[str] = None,
    stt_model: Optional[str] = None,
    tts_engine: Optional[str] = None,
) -> None:
    stt_engine = (
        get_transcription_engine(stt_model)
        if stt_model is not None
        else "not_started"
    )
    logger.info(
        "voice_request id=%s stt_ms=%d ai_ms=%d tts_ms=%d total_ms=%d status=%s stt_engine=%s tts_engine=%s%s",
        request_id,
        timings.get("stt_ms", 0),
        timings.get("ai_ms", 0),
        timings.get("tts_ms", 0),
        total_ms,
        status,
        stt_engine,
        tts_engine or "not_started",
        f" transcript={transcript!r}" if transcript is not None else "",
    )


def _defer_http_voice_log(
    request_id: str,
    timings: dict[str, int],
    request_started_at: float,
    status: str,
    transcript: Optional[str] = None,
    stt_model: Optional[str] = None,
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
        "transcript": transcript,
        "stt_model": stt_model,
        "stored_at": now,
    }


def _finish_http_voice_log(
    request_id: str,
    tts_ms: int,
    status: str,
    tts_started_at: float,
    tts_engine: Optional[str] = None,
) -> None:
    metrics = pending_http_voice_metrics.pop(request_id, None)
    timings = metrics["timings"] if metrics else {"stt_ms": 0, "ai_ms": 0}
    timings["tts_ms"] = tts_ms
    request_started_at = (
        metrics["request_started_at"] if metrics else tts_started_at
    )
    total_ms = round((time.perf_counter() - request_started_at) * 1000)
    transcript = metrics.get("transcript") if metrics else None
    stt_model = metrics.get("stt_model") if metrics else None
    _log_voice_request(
        request_id,
        timings,
        total_ms,
        status,
        transcript,
        stt_model,
        tts_engine,
    )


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
    transcript: Optional[str] = None
    stt_model: Optional[str] = None
    tts_engine: Optional[str] = None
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
        error_step = "settings"
        settings = await run_in_threadpool(get_audio_settings, user["id"])
        stt_model = get_transcription_engine(
            settings.get("stt_model", DEFAULT_STT_MODEL)
        )
        error_step = "stt"
        started_at = time.perf_counter()
        try:
            transcript = await run_in_threadpool(
                transcribe_pcm,
                bytes(audio),
                stt_model,
            )
        finally:
            timings["stt_ms"] = round((time.perf_counter() - started_at) * 1000)
        if transcript is None:
            raise RuntimeError("Speech recognition is not configured.")
        if not transcript:
            outcome = "no_speech"
            await websocket.send_json({"type": "complete", "status": outcome})
            return

        error_step = "tts"
        sentence_queue: asyncio.Queue[Optional[str]] = asyncio.Queue()
        ai_text_received = False
        sentence_index = 0

        async def on_ai_text(delta: str) -> None:
            nonlocal ai_text_received
            ai_text_received = True
            await sentence_queue.put(delta)

        async def synthesize_and_send(sentence: str) -> None:
            nonlocal tts_started_at, sentence_index, tts_engine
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
            tts_engine = _tts_engine_name(settings["tts_voice"])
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
        await manager.broadcast({
            "event_id": request_id,
            "reply": result.get("answer", ""),
            "transcript": transcript,
            "status": outcome,
            "tool": result.get("tool"),
            "source": "esp32",
            "device_id": websocket.headers.get("x-device-id") or "esp32-s3",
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
        _log_voice_request(
            request_id,
            timings,
            total_ms,
            outcome,
            transcript,
            stt_model,
            tts_engine,
        )


@app.post("/chat", response_model=ChatResponse)
async def chat(req: ChatRequest, request: Request):
    if req.device_id == "esp32-s3" and req.text.strip().casefold() == "boot":
        return ChatResponse(reply="Backend connected.", status="ok", intent="health_check", device_id=req.device_id)

    user = current_user(request)
    source = "esp32" if (req.device_id and "esp" in req.device_id.lower()) else "web"
    session_id = req.session_id or user["id"]
    device_source = "device" if has_valid_device_token(request) else "web"
    result = await route_conversation_message(
        req.text,
        user["id"],
        session_id,
        device_source,
        pomodoro_context=req.pomodoro_context,
    )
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


@app.put("/reminders/{reminder_id}")
def update_reminder_endpoint(
    reminder_id: str,
    req: ReminderUpdateRequest,
    request: Request,
):
    user = current_user(request)
    try:
        result = mcp_module.update_reminder(
            reminder_id,
            req.title,
            req.remind_at,
            None if user["id"] == "local-user" else user["id"],
        )
    except (TypeError, ValueError, sqlite3.Error) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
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
        call_tool(
            "delete_reminder",
            {"reminder_id": reminder_id},
            user["id"],
            confirm_delete_reminder=True,
        )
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
        arguments = mcp_module._validate_update_task_arguments({
            "task_id": task_id,
            "fields": req.arguments,
        })
        effective_user_id = None if user["id"] == "local-user" else user["id"]
        result = mcp_module.update_task(
            arguments["task_id"],
            arguments["fields"],
            effective_user_id,
        )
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


@app.patch("/voice-notes/{note_id}")
def update_voice_note_endpoint(
    note_id: str,
    req: VoiceNoteUpdateRequest,
    request: Request,
):
    user = current_user(request)
    transcript = req.transcript.strip()
    if not transcript:
        raise HTTPException(status_code=422, detail="Voice note transcript cannot be empty.")
    try:
        note = update_voice_note(user["id"], note_id, transcript)
    except ValueError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    if not note:
        raise HTTPException(status_code=404, detail="Voice note not found.")
    return {"status": "ok", "note": note}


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
    stt_model: Optional[str] = None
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
        settings = await run_in_threadpool(get_audio_settings, user["id"])
        stt_model = get_transcription_engine(
            settings.get("stt_model", DEFAULT_STT_MODEL)
        )
        transcript = await run_in_threadpool(
            transcribe_pcm,
            audio_bytes,
            stt_model,
        )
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
            stt_model=stt_model,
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
            stt_model=stt_model,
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
            transcript,
            stt_model,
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
                transcript,
                stt_model,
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
            _defer_http_voice_log(
                request_id,
                timings,
                request_started_at,
                "error",
                transcript,
                stt_model,
            )
            return AudioResponse(
                status="error",
                message=f"Could not save the voice note: {error}",
                bytes_received=len(audio_bytes),
                transcript=note_text,
                answer="I couldn't save that voice note. Please try again.",
                device_id=request.headers.get("x-device-id"),
            )
        _defer_http_voice_log(
            request_id,
            timings,
            request_started_at,
            "note_saved",
            transcript,
            stt_model,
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
    _defer_http_voice_log(
        request_id,
        timings,
        request_started_at,
        audio_status,
        transcript,
        stt_model,
    )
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


PIPER_TTS_VOICES = (
    "en_US-hfc_female-medium.onnx",
    "en_US-hfc_male-medium.onnx",
)

AZURE_TTS_VOICES = (
    (
        "azure:en-US-Bree:DragonHDLatestNeural",
        "Bree (online, female)",
        "en-US-Bree:DragonHDLatestNeural",
    ),
    ("azure:en-US-AmberNeural", "Amber (online, female)", "en-US-AmberNeural"),
    (
        "azure:en-US-Jane:DragonHDLatestNeural",
        "Jane (online, female)",
        "en-US-Jane:DragonHDLatestNeural",
    ),
    (
        "azure:en-US-BrandonMultilingualNeural",
        "Brandon (online, male)",
        "en-US-BrandonMultilingualNeural",
    ),
    (
        "azure:en-US-Tyler:DragonHDFlashLatestNeural",
        "Tyler (online, male)",
        "en-US-Tyler:DragonHDFlashLatestNeural",
    ),
)

AZURE_SPEECH_RATES = {
    "slow": "-20%",
    "normal": "+0%",
    "fast": "+20%",
}


def available_tts_voices() -> list[dict[str, Any]]:
    voices = []
    for model_name in PIPER_TTS_VOICES:
        model_path = piper_models_directory() / model_name
        if not model_path.is_file():
            continue
        voice_name = model_path.stem.removeprefix("en_US-").rsplit("-", 1)[0]
        label = voice_name.replace("_", " ").title().replace("Hfc", "HFC")
        voices.append({"id": model_name, "label": f"{label} (offline)", "available": True})
    voices.extend(
        {
            "id": voice_id,
            "label": label,
            "available": azure_speech_is_configured(),
        }
        for voice_id, label, _ in AZURE_TTS_VOICES
    )
    return voices


def _get_audio_settings_for_user(user_id: str) -> dict[str, Any]:
    settings = get_audio_settings(user_id)
    voice_ids = {voice["id"] for voice in available_tts_voices()}
    if settings["tts_voice"] in voice_ids:
        return settings
    try:
        return save_audio_settings(user_id, {"tts_voice": DEFAULT_TTS_VOICE})
    except ValueError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


def available_stt_models() -> list[dict[str, str]]:
    models = [
        {"id": "small.en", "label": "Whisper small.en (more accurate, slower)"},
        {"id": "base.en", "label": "Whisper base.en (less accurate, faster)"},
    ]
    if azure_speech_is_configured():
        models.insert(0, {"id": "azure", "label": "Azure Speech-to-Text (online)"})
    return models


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

    spoken_text = escape(text)
    if ":Dragon" not in voice_name:
        spoken_text = f"<prosody rate='{AZURE_SPEECH_RATES[speech_rate]}'>{spoken_text}</prosody>"
    ssml = (
        "<speak version='1.0' xml:lang='en-US'>"
        f"<voice name='{voice_name}'>{spoken_text}</voice>"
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


def _tts_engine_name(voice_name: Optional[str]) -> str:
    return "azure" if voice_name and voice_name.startswith("azure:") else "piper"


def synthesize_speech_pcm(
    text: str,
    voice_name: Optional[str] = None,
    speech_rate: str = DEFAULT_TTS_RATE,
) -> bytes:
    if speech_rate not in TTS_RATES:
        raise ValueError("Unsupported speech rate.")
    if _tts_engine_name(voice_name) == "azure":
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


@app.delete("/memory/{message_id}")
def delete_memory_message_endpoint(
    message_id: str,
    request: Request,
    session_id: str = "default",
):
    user = current_user(request)
    target_session = session_id if user["id"] == "local-user" else user["id"]
    deleted = delete_memory_message(
        message_id,
        target_session,
        user_id=None if user["id"] == "local-user" else user["id"],
    )
    if not deleted:
        raise HTTPException(status_code=404, detail="Conversation message not found.")
    return {"status": "ok", "message_id": message_id}


@lru_cache(maxsize=2)
def get_transcription_model(model_name: str = "small.en"):
    from faster_whisper import WhisperModel

    return WhisperModel(
        model_name,
        device="cpu",
        compute_type="int8",
    )


def get_transcription_engine(stt_model: Optional[str] = None) -> str:
    if stt_model is None:
        stt_model = os.getenv("KASARITA_STT_ENGINE", DEFAULT_STT_MODEL).strip().lower()
        if stt_model == "whisper":
            stt_model = os.getenv("WHISPER_MODEL", "small.en").strip().lower()
    if not isinstance(stt_model, str) or stt_model not in STT_MODELS:
        raise ValueError(f"Unsupported speech recognition model: {stt_model}")
    return stt_model


def azure_speech_is_configured() -> bool:
    region = os.getenv("AZURE_SPEECH_REGION", "").strip().lower()
    return bool(os.getenv("AZURE_SPEECH_KEY", "").strip() and re.fullmatch(r"[a-z0-9-]+", region))


def transcribe_azure_pcm(audio_bytes: bytes) -> str:
    if not azure_speech_is_configured():
        raise RuntimeError(
            "Azure speech recognition requires AZURE_SPEECH_KEY and AZURE_SPEECH_REGION."
        )
    try:
        import azure.cognitiveservices.speech as speechsdk
    except ImportError as error:
        raise RuntimeError(
            "Azure Speech SDK is not installed. Install backend requirements."
        ) from error

    speech_config = speechsdk.SpeechConfig(
        subscription=os.environ["AZURE_SPEECH_KEY"].strip(),
        region=os.environ["AZURE_SPEECH_REGION"].strip().lower(),
    )
    speech_config.speech_recognition_language = "en-US"
    audio_format = speechsdk.audio.AudioStreamFormat(
        samples_per_second=16000,
        bits_per_sample=16,
        channels=1,
    )
    push_stream = speechsdk.audio.PushAudioInputStream(stream_format=audio_format)
    audio_config = speechsdk.audio.AudioConfig(stream=push_stream)
    recognizer = speechsdk.SpeechRecognizer(
        speech_config=speech_config,
        audio_config=audio_config,
    )
    recognition = recognizer.recognize_once_async()
    try:
        chunk_size = 3200
        for offset in range(0, len(audio_bytes), chunk_size):
            push_stream.write(audio_bytes[offset : offset + chunk_size])
    finally:
        push_stream.close()
    result = recognition.get()

    if result.reason == speechsdk.ResultReason.RecognizedSpeech:
        return result.text.strip()
    if result.reason == speechsdk.ResultReason.NoMatch:
        return ""
    if result.reason == speechsdk.ResultReason.Canceled:
        details = speechsdk.CancellationDetails.from_result(result)
        raise RuntimeError(
            f"Azure speech recognition failed ({details.reason}; {details.error_code})."
        )
    raise RuntimeError("Azure speech recognition returned an unsupported result.")


def pcm_to_wav(audio_bytes: bytes) -> io.BytesIO:
    wav_buffer = io.BytesIO()
    with wave.open(wav_buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(16000)
        wav_file.writeframes(audio_bytes)
    wav_buffer.seek(0)
    return wav_buffer


def transcribe_pcm(
    audio_bytes: bytes,
    stt_model: Optional[str] = None,
) -> Optional[str]:
    engine = get_transcription_engine(stt_model)
    if engine == "azure":
        return transcribe_azure_pcm(audio_bytes)
    if engine in {"small.en", "base.en"}:
        try:
            model = get_transcription_model(engine)
        except ImportError:
            return None
        wav_buffer = pcm_to_wav(audio_bytes)
        segments, _ = model.transcribe(wav_buffer, beam_size=5, vad_filter=True)
        return " ".join(segment.text.strip() for segment in segments).strip()

    raise ValueError(f"Unsupported speech recognition engine: {engine}")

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
