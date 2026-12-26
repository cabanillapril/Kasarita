import os
import re
import json
import sqlite3
import httpx
import calendar
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from uuid import uuid4

DEFAULT_SPEAKER_VOLUME = 100
DEFAULT_TTS_VOICE = "en_US-hfc_female-medium.onnx"
DEFAULT_TTS_RATE = "normal"
TTS_RATES = {"slow", "normal", "fast"}
TASK_PRIORITIES = {"low", "medium", "high"}


def normalize_task_priority(priority: Optional[str]) -> str:
    normalized = str(priority or "").strip().lower()
    return normalized if normalized in TASK_PRIORITIES else "medium"


def normalize_task_status(status: str) -> str:
    if not isinstance(status, str):
        raise ValueError("Task status must be a string")
    normalized = status.strip().lower().replace("_", " ")
    if normalized in {"completed", "done"}:
        return "completed"
    if normalized == "in progress":
        return "in_progress"
    if normalized in {"pending", "to do", "todo"}:
        return "pending"
    raise ValueError(f"Unsupported task status: {status}")


def database_path() -> Path:
    return Path(os.getenv("KASARITA_DB_PATH", "data/kasarita.db"))


def use_supabase() -> bool:
    return bool(os.getenv("SUPABASE_URL") and os.getenv("SUPABASE_KEY"))


def normalize_chip_uid(chip_uid: str) -> str:
    normalized = re.sub(r"[^0-9a-f]", "", chip_uid.lower())
    if not normalized:
        raise ValueError("A valid chip UID is required")
    return normalized.upper()


def chip_uid_exists(chip_uid: str) -> bool:
    normalized_uid = normalize_chip_uid(chip_uid)
    if use_supabase():
        return bool(supabase_request("GET", "chip_credentials", params={"chip_uid": f"eq.{normalized_uid}", "select": "user_id"}))
    initialize_database()
    with connect() as connection:
        return connection.execute("SELECT 1 FROM chip_credentials WHERE chip_uid = ?", (normalized_uid,)).fetchone() is not None


def enroll_chip(user_id: str, chip_uid: str) -> dict[str, Any]:
    normalized_uid = normalize_chip_uid(chip_uid)
    record = {"user_id": user_id, "chip_uid": normalized_uid, "created_at": datetime.now(timezone.utc).isoformat()}
    if use_supabase():
        existing = supabase_request(
            "GET",
            "chip_credentials",
            params={"chip_uid": f"eq.{normalized_uid}", "select": "user_id"},
        )
        if existing and existing[0]["user_id"] != user_id:
            raise ValueError("This RFID card is already linked to another account.")
        return supabase_request("POST", "chip_credentials", json=record)[0]
    initialize_database()
    with connect() as connection:
        existing = connection.execute(
            "SELECT user_id FROM chip_credentials WHERE chip_uid = ?",
            (normalized_uid,),
        ).fetchone()
        if existing and existing["user_id"] != user_id:
            raise ValueError("This RFID card is already linked to another account.")
        connection.execute("INSERT OR REPLACE INTO chip_credentials (user_id, chip_uid, created_at) VALUES (?, ?, ?)",
                           (user_id, normalized_uid, record["created_at"]))
    return {"user_id": user_id, "created_at": record["created_at"]}


def verify_chip(chip_uid: str) -> Optional[str]:
    normalized_uid = normalize_chip_uid(chip_uid)
    if use_supabase():
        result = supabase_request("GET", "chip_credentials", params={"chip_uid": f"eq.{normalized_uid}", "select": "user_id"})
        return result[0]["user_id"] if result else None
    initialize_database()
    with connect() as connection:
        row = connection.execute("SELECT user_id FROM chip_credentials WHERE chip_uid = ?", (normalized_uid,)).fetchone()
    return row["user_id"] if row else None


def supabase_request(method: str, table: str, **kwargs: Any) -> list[dict[str, Any]]:
    url = f"{os.environ['SUPABASE_URL'].rstrip('/')}/rest/v1/{table}"
    headers = {
        "apikey": os.environ["SUPABASE_KEY"],
        "Authorization": f"Bearer {os.environ['SUPABASE_KEY']}",
        "Content-Type": "application/json",
        "Prefer": "return=representation",
    }
    try:
        response = httpx.request(method, url, headers=headers, timeout=15, **kwargs)
        response.raise_for_status()
    except httpx.HTTPStatusError as error:
        detail = error.response.text[:300]
        raise ValueError(f"Supabase returned HTTP {error.response.status_code}: {detail}") from error
    except httpx.HTTPError as error:
        raise ValueError(f"Could not reach Supabase: {error}") from error
    return response.json() if response.content else []


def is_missing_supabase_column(error: ValueError, column: str) -> bool:
    detail = str(error).lower()
    return column in detail and ("column" in detail or "schema cache" in detail)


def connect() -> sqlite3.Connection:
    path = database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    return connection


def initialize_database() -> None:
    with connect() as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY,
                user_id TEXT,
                title TEXT NOT NULL,
                subject TEXT NOT NULL DEFAULT 'General',
                due_date TEXT,
                priority TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                completed_on TEXT
            );
            CREATE TABLE IF NOT EXISTS reminders (
                id TEXT PRIMARY KEY,
                user_id TEXT,
                title TEXT NOT NULL,
                remind_at TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS conversation_memory (
                id TEXT PRIMARY KEY,
                user_id TEXT,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS study_progress (
                user_id TEXT PRIMARY KEY,
                progress_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS voice_notes (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                transcript TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS user_preferences (
                user_id TEXT PRIMARY KEY,
                speaker_volume INTEGER NOT NULL DEFAULT 100 CHECK (speaker_volume BETWEEN 0 AND 100),
                tts_voice TEXT NOT NULL DEFAULT 'en_US-hfc_female-medium.onnx',
                tts_rate TEXT NOT NULL DEFAULT 'normal'
                    CHECK (tts_rate IN ('slow', 'normal', 'fast')),
                stt_provider TEXT NOT NULL DEFAULT 'local',
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chip_credentials (
                user_id TEXT PRIMARY KEY,
                chip_uid TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL
            );
            """
        )
        for table, column in (("tasks", "user_id"), ("reminders", "user_id"), ("conversation_memory", "user_id")):
            columns = {row["name"] for row in connection.execute(f"PRAGMA table_info({table})").fetchall()}
            if column not in columns:
                connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
        preference_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(user_preferences)").fetchall()
        }
        if "tts_voice" not in preference_columns:
            connection.execute(
                "ALTER TABLE user_preferences ADD COLUMN tts_voice TEXT NOT NULL "
                "DEFAULT 'en_US-hfc_female-medium.onnx'"
            )
        if "tts_rate" not in preference_columns:
            connection.execute(
                "ALTER TABLE user_preferences ADD COLUMN tts_rate TEXT NOT NULL "
                "DEFAULT 'normal' CHECK (tts_rate IN ('slow', 'normal', 'fast'))"
            )
        if "stt_provider" not in preference_columns:
            connection.execute(
                "ALTER TABLE user_preferences ADD COLUMN stt_provider TEXT NOT NULL DEFAULT 'local'"
            )
        task_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(tasks)").fetchall()
        }
        if "subject" not in task_columns:
            connection.execute(
                "ALTER TABLE tasks ADD COLUMN subject TEXT NOT NULL DEFAULT 'General'"
            )
        if "completed_on" not in task_columns:
            connection.execute("ALTER TABLE tasks ADD COLUMN completed_on TEXT")
        connection.execute(
            "UPDATE tasks SET priority = 'medium' "
            "WHERE lower(trim(coalesce(priority, ''))) NOT IN ('low', 'medium', 'high')"
        )
        reminder_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(reminders)").fetchall()
        }
        if "status" not in reminder_columns:
            connection.execute(
                "ALTER TABLE reminders ADD COLUMN status TEXT NOT NULL DEFAULT 'pending'"
            )
        chip_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(chip_credentials)").fetchall()
        }
        if "chip_hash" in chip_columns and "chip_uid" not in chip_columns:
            connection.execute("ALTER TABLE chip_credentials RENAME TO chip_credentials_hashed")
            connection.execute(
                """
                CREATE TABLE chip_credentials (
                    user_id TEXT PRIMARY KEY,
                    chip_uid TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL
                )
                """
            )
            connection.execute("DROP TABLE chip_credentials_hashed")


def get_audio_settings(user_id: str) -> dict[str, Any]:
    defaults = {
        "speaker_volume": DEFAULT_SPEAKER_VOLUME,
        "tts_voice": DEFAULT_TTS_VOICE,
        "tts_rate": DEFAULT_TTS_RATE,
    }
    if use_supabase() and user_id != "local-user":
        try:
            result = supabase_request(
                "GET",
                "user_preferences",
                params={
                    "user_id": f"eq.{user_id}",
                    "select": "speaker_volume,tts_voice,tts_rate",
                },
            )
        except ValueError as error:
            if not is_missing_supabase_column(error, "tts_rate"):
                raise
            result = supabase_request(
                "GET",
                "user_preferences",
                params={
                    "user_id": f"eq.{user_id}",
                    "select": "speaker_volume,tts_voice",
                },
            )
            if not result:
                return defaults
            return {
                "speaker_volume": int(result[0]["speaker_volume"]),
                "tts_voice": result[0]["tts_voice"],
                "tts_rate": DEFAULT_TTS_RATE,
            }
        if not result:
            return defaults
        return {
            "speaker_volume": int(result[0]["speaker_volume"]),
            "tts_voice": result[0]["tts_voice"],
            "tts_rate": result[0]["tts_rate"],
        }

    initialize_database()
    with connect() as connection:
        row = connection.execute(
            "SELECT speaker_volume, tts_voice, tts_rate FROM user_preferences WHERE user_id = ?",
            (user_id,),
        ).fetchone()
    if not row:
        return defaults
    return {
        "speaker_volume": int(row["speaker_volume"]),
        "tts_voice": row["tts_voice"],
        "tts_rate": row["tts_rate"],
    }


def save_audio_settings(user_id: str, updates: dict[str, Any]) -> dict[str, Any]:
    valid_fields = {"speaker_volume", "tts_voice", "tts_rate"}
    if not updates or not set(updates).issubset(valid_fields):
        raise ValueError("At least one valid audio setting is required.")
    if "speaker_volume" in updates:
        volume = updates["speaker_volume"]
        if not isinstance(volume, int) or not 0 <= volume <= 100:
            raise ValueError("Speaker volume must be between 0 and 100.")
    if "tts_voice" in updates:
        voice = updates["tts_voice"]
        if not isinstance(voice, str) or not re.fullmatch(
            r"(?:[A-Za-z0-9_-]+\.onnx|azure:[A-Za-z0-9-]+)",
            voice,
        ):
            raise ValueError("Select an available assistant voice.")
    if "tts_rate" in updates and updates["tts_rate"] not in TTS_RATES:
        raise ValueError("Speech rate must be slow, normal, or fast.")
    if use_supabase() and user_id != "local-user":
        legacy_schema = False
        try:
            existing = supabase_request(
                "GET",
                "user_preferences",
                params={
                    "user_id": f"eq.{user_id}",
                    "select": "speaker_volume,tts_voice,tts_rate",
                },
            )
        except ValueError as error:
            if not is_missing_supabase_column(error, "tts_rate"):
                raise
            if "tts_rate" in updates:
                raise ValueError(
                    "Apply backend/supabase_schema.sql before saving Azure speech speed."
                ) from error
            legacy_schema = True
            existing = supabase_request(
                "GET",
                "user_preferences",
                params={
                    "user_id": f"eq.{user_id}",
                    "select": "speaker_volume,tts_voice",
                },
            )
        current_settings = (
            {
                "speaker_volume": int(existing[0]["speaker_volume"]),
                "tts_voice": existing[0]["tts_voice"],
                "tts_rate": existing[0].get("tts_rate", DEFAULT_TTS_RATE),
            }
            if existing
            else {
                "speaker_volume": DEFAULT_SPEAKER_VOLUME,
                "tts_voice": DEFAULT_TTS_VOICE,
                "tts_rate": DEFAULT_TTS_RATE,
            }
        )
        settings = {**current_settings, **updates}
        updated_at = datetime.now(timezone.utc).isoformat()
        if existing:
            supabase_request(
                "PATCH",
                "user_preferences",
                params={"user_id": f"eq.{user_id}"},
                json={**updates, "updated_at": updated_at},
            )
        else:
            new_settings = {"user_id": user_id, **settings, "updated_at": updated_at}
            if legacy_schema:
                new_settings.pop("tts_rate")
            supabase_request(
                "POST",
                "user_preferences",
                json=new_settings,
            )
        return settings

    settings = {**get_audio_settings(user_id), **updates}
    updated_at = datetime.now(timezone.utc).isoformat()
    initialize_database()
    with connect() as connection:
        connection.execute(
            """
            INSERT INTO user_preferences (
                user_id, speaker_volume, tts_voice, tts_rate, updated_at
            )
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                speaker_volume = excluded.speaker_volume,
                tts_voice = excluded.tts_voice,
                tts_rate = excluded.tts_rate,
                updated_at = excluded.updated_at
            """,
            (
                user_id,
                settings["speaker_volume"],
                settings["tts_voice"],
                settings["tts_rate"],
                updated_at,
            ),
        )
    return settings


def get_speaker_volume(user_id: str) -> int:
    return get_audio_settings(user_id)["speaker_volume"]


def save_speaker_volume(user_id: str, speaker_volume: int) -> int:
    return save_audio_settings(user_id, {"speaker_volume": speaker_volume})["speaker_volume"]


def get_study_progress(user_id: str) -> dict[str, Any] | None:
    if use_supabase():
        if user_id == "local-user":
            return None
        result = supabase_request(
            "GET",
            "study_progress",
            params={"user_id": f"eq.{user_id}", "select": "progress"},
        )
        return result[0]["progress"] if result else None
    initialize_database()
    with connect() as connection:
        row = connection.execute(
            "SELECT progress_json FROM study_progress WHERE user_id = ?",
            (user_id,),
        ).fetchone()
    return json.loads(row["progress_json"]) if row else None


def save_study_progress(user_id: str, progress: dict[str, Any]) -> dict[str, Any]:
    if use_supabase():
        if user_id == "local-user":
            return progress
        record = {"user_id": user_id, "progress": progress}
        updated = supabase_request(
            "PATCH",
            "study_progress",
            params={"user_id": f"eq.{user_id}"},
            json={"progress": progress, "updated_at": datetime.now(timezone.utc).isoformat()},
        )
        if updated:
            return updated[0]["progress"]
        return supabase_request("POST", "study_progress", json=record)[0]["progress"]
    initialize_database()
    with connect() as connection:
        connection.execute(
            """
            INSERT INTO study_progress (user_id, progress_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                progress_json = excluded.progress_json,
                updated_at = excluded.updated_at
            """,
            (user_id, json.dumps(progress), datetime.now(timezone.utc).isoformat()),
        )
    return progress


def save_voice_note(user_id: str, transcript: str) -> dict[str, Any]:
    note = {
        "id": str(uuid4()),
        "user_id": user_id,
        "transcript": transcript,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    if use_supabase():
        if not user_id or user_id == "local-user":
            raise ValueError("Sign in and link the ESP32 to save voice notes.")
        return supabase_request("POST", "voice_notes", json=note)[0]

    initialize_database()
    with connect() as connection:
        connection.execute(
            "INSERT INTO voice_notes (id, user_id, transcript, created_at) VALUES (?, ?, ?, ?)",
            (note["id"], note["user_id"], note["transcript"], note["created_at"]),
        )
    return note


def get_voice_notes(user_id: str) -> list[dict[str, Any]]:
    if use_supabase():
        if not user_id or user_id == "local-user":
            return []
        return supabase_request(
            "GET",
            "voice_notes",
            params={
                "select": "id,transcript,created_at",
                "user_id": f"eq.{user_id}",
                "order": "created_at.desc",
            },
        )

    initialize_database()
    with connect() as connection:
        rows = connection.execute(
            "SELECT id, transcript, created_at FROM voice_notes WHERE user_id = ? ORDER BY created_at DESC",
            (user_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_voice_note(user_id: str, note_id: str) -> dict[str, Any] | None:
    if use_supabase():
        if not user_id or user_id == "local-user":
            return None
        result = supabase_request(
            "GET",
            "voice_notes",
            params={
                "select": "id,transcript,created_at",
                "user_id": f"eq.{user_id}",
                "id": f"eq.{note_id}",
            },
        )
        return result[0] if result else None

    initialize_database()
    with connect() as connection:
        row = connection.execute(
            "SELECT id, transcript, created_at FROM voice_notes WHERE user_id = ? AND id = ?",
            (user_id, note_id),
        ).fetchone()
    return dict(row) if row else None


def delete_voice_note(user_id: str, note_id: str) -> bool:
    if use_supabase():
        if not user_id or user_id == "local-user":
            return False
        result = supabase_request(
            "DELETE",
            "voice_notes",
            params={"user_id": f"eq.{user_id}", "id": f"eq.{note_id}"},
        )
        return bool(result)

    initialize_database()
    with connect() as connection:
        cursor = connection.execute(
            "DELETE FROM voice_notes WHERE user_id = ? AND id = ?",
            (user_id, note_id),
        )
    return cursor.rowcount > 0


def clean_for_speech(text: str) -> str:
    """Sanitizes text so it sounds completely natural when read by Text-To-Speech (TTS),
    removing all robotic markdown characters, headers, bullet symbols, asterisks, etc."""
    if not text:
        return ""

    # Remove code blocks
    text = re.sub(r"```[\s\S]*?```", " ", text)
    # Inline code
    text = re.sub(r"`([^`]+)`", r"\1", text)
    # Strip markdown bold, italics, strikethrough (***, **, *, __, _, ~~)
    text = re.sub(r"\*{1,3}([^*]+)\*{1,3}", r"\1", text)
    text = re.sub(r"_{1,3}([^_]+)_{1,3}", r"\1", text)
    text = re.sub(r"~{1,2}([^~]+)~{1,2}", r"\1", text)
    # Strip markdown headers (#, ##, ###, etc.)
    text = re.sub(r"^\s*#{1,6}\s*", "", text, flags=re.MULTILINE)
    # Strip blockquotes (> )
    text = re.sub(r"^\s*>\s*", "", text, flags=re.MULTILINE)
    # Strip horizontal rules (---, ***, ___)
    text = re.sub(r"^\s*[-*_]{3,}\s*$", "", text, flags=re.MULTILINE)
    # Strip bullet symbols (* , - , + ) at line starts
    text = re.sub(r"^\s*[\*\-\+]\s+", "", text, flags=re.MULTILINE)
    # Strip numbered list markers (1. , 2. ) at line starts
    text = re.sub(r"^\s*\d+\.\s+", "", text, flags=re.MULTILINE)
    # Strip emoji characters so TTS doesn't read symbol names
    text = re.sub(r"[\U00010000-\U0010ffff]", "", text)
    # Strip stray markdown symbols and robotic characters
    text = re.sub(r"[\*#~`|\[\]{}]", "", text)
    # Collapse multiple dashes or underscores (e.g. --- or ___)
    text = re.sub(r"[-_]{2,}", " ", text)
    # Clean up multiple newlines or spaces into smooth spoken sentences
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    text = " ".join(lines)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def add_memory_message(session_id: str, role: str, content: str, user_id: Optional[str] = None) -> dict[str, Any]:
    """Stores a conversational message in memory for context continuity."""
    session = session_id or "default"
    msg = {
        "id": str(uuid4()),
        "session_id": session,
        "role": role,
        "content": content.strip(),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    if user_id and user_id != "local-user":
        msg["user_id"] = user_id
    if use_supabase():
        return supabase_request("POST", "conversation_memory", json=msg)[0]
    initialize_database()
    with connect() as connection:
        connection.execute(
            "INSERT INTO conversation_memory (id, user_id, session_id, role, content, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (msg["id"], msg.get("user_id"), msg["session_id"], msg["role"], msg["content"], msg["created_at"]),
        )
    return msg


def get_memory_messages(session_id: str, limit: int = 10, user_id: Optional[str] = None) -> list[dict[str, Any]]:
    """Retrieves the recent conversation history for a given session."""
    session = session_id or "default"
    if use_supabase():
        params = {"session_id": f"eq.{session}", "select": "*", "order": "created_at.desc", "limit": str(limit)}
        if user_id: params["user_id"] = f"eq.{user_id}"
        return supabase_request(
            "GET",
            "conversation_memory",
            params=params,
        )[::-1]
    initialize_database()
    with connect() as connection:
        rows = connection.execute(
            "SELECT * FROM conversation_memory WHERE session_id = ?" + (" AND user_id = ?" if user_id else "") + " ORDER BY created_at DESC LIMIT ?",
            (session, user_id, limit) if user_id else (session, limit),
        ).fetchall()
    return [row_to_dict(row) for row in reversed(rows)]


def clear_memory(session_id: str, user_id: Optional[str] = None) -> None:
    """Clears conversation memory for a session."""
    session = session_id or "default"
    if use_supabase():
        params = {"session_id": f"eq.{session}"}
        if user_id: params["user_id"] = f"eq.{user_id}"
        supabase_request("DELETE", "conversation_memory", params=params)
        return
    initialize_database()
    with connect() as connection:
        connection.execute("DELETE FROM conversation_memory WHERE session_id = ?" + (" AND user_id = ?" if user_id else ""), (session, user_id) if user_id else (session,))



def row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    result = dict(row)
    if result.get("user_id") is None:
        result.pop("user_id", None)
    return result


TOOL_DEFINITIONS = [
    {"name": "create_task", "description": "Create a pending task."},
    {"name": "get_tasks", "description": "Return saved tasks."},
    {"name": "complete_task", "description": "Mark a task as completed."},
    {"name": "delete_task", "description": "Delete a task."},
    {"name": "create_reminder", "description": "Create a reminder."},
    {"name": "get_schedule", "description": "Return saved reminders."},
    {"name": "complete_reminder", "description": "Mark a saved reminder as done."},
    {"name": "delete_reminder", "description": "Delete a saved reminder."},
]

OPENAI_TOOL_DEFINITIONS = [
    {
        "type": "function",
        "function": {
            "name": "create_task",
            "description": "Create a new pending task for the student.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "The title or description of the task to create."},
                    "subject": {"type": "string", "description": "The subject associated with this task."},
                    "due_date": {"type": "string", "description": "Optional due date; accepts calendar dates, weekdays, today, and tomorrow."},
                    "priority": {"type": "string", "enum": ["low", "medium", "high"], "description": "Task priority level."}
                },
                "required": ["title"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_tasks",
            "description": "Retrieve all saved tasks.",
            "parameters": {"type": "object", "properties": {}}
        }
    },
    {
        "type": "function",
        "function": {
            "name": "complete_task",
            "description": "Mark an existing task as completed using its task_id or title search term.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "The ID or title search term of the task to complete."}
                },
                "required": ["task_id"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "delete_task",
            "description": "Delete or remove an existing task using its task_id or title search term.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "The ID or title search term of the task to delete."}
                },
                "required": ["task_id"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "create_reminder",
            "description": "Create a new reminder.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "The title of the reminder."},
                    "remind_at": {"type": "string", "description": "Optional calendar date or date/time for the reminder; spoken dates are resolved using UTC."}
                },
                "required": ["title"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_schedule",
            "description": "Retrieve all saved reminders and schedule items.",
            "parameters": {"type": "object", "properties": {}}
        }
    },
    {
        "type": "function",
        "function": {
            "name": "complete_reminder",
            "description": "Mark a saved reminder as done by its ID.",
            "parameters": {
                "type": "object",
                "properties": {"reminder_id": {"type": "string"}},
                "required": ["reminder_id"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "delete_reminder",
            "description": "Delete a saved reminder by its ID.",
            "parameters": {
                "type": "object",
                "properties": {"reminder_id": {"type": "string"}},
                "required": ["reminder_id"]
            }
        }
    }
]


_MONTHS = {
    name.casefold(): month
    for month, name in enumerate(calendar.month_name)
    if name
}
_MONTHS.update({
    name.casefold(): month
    for month, name in enumerate(calendar.month_abbr)
    if name
})
_WEEKDAYS = {
    name.casefold(): weekday
    for weekday, name in enumerate(calendar.day_name)
}
_DAY_WORDS = {
    "first": 1, "1st": 1,
    "second": 2, "2nd": 2,
    "third": 3, "3rd": 3,
    "fourth": 4, "4th": 4,
    "fifth": 5, "5th": 5,
    "sixth": 6, "6th": 6,
    "seventh": 7, "7th": 7,
    "eighth": 8, "8th": 8,
    "ninth": 9, "9th": 9,
    "tenth": 10, "10th": 10,
    "eleventh": 11, "11th": 11,
    "twelfth": 12, "12th": 12,
    "thirteenth": 13, "13th": 13,
    "fourteenth": 14, "14th": 14,
    "fifteenth": 15, "15th": 15,
    "sixteenth": 16, "16th": 16,
    "seventeenth": 17, "17th": 17,
    "eighteenth": 18, "18th": 18,
    "nineteenth": 19, "19th": 19,
    "twentieth": 20, "20th": 20,
    "twenty-first": 21, "21st": 21,
    "twenty-second": 22, "22nd": 22,
    "twenty-third": 23, "23rd": 23,
    "twenty-fourth": 24, "24th": 24,
    "twenty-fifth": 25, "25th": 25,
    "twenty-sixth": 26, "26th": 26,
    "twenty-seventh": 27, "27th": 27,
    "twenty-eighth": 28, "28th": 28,
    "twenty-ninth": 29, "29th": 29,
    "thirtieth": 30, "30th": 30,
    "thirty-first": 31, "31st": 31,
}
_DAY_TOKEN = r"(?:\d{1,2}(?:st|nd|rd|th)?|" + "|".join(
    sorted((re.escape(word) for word in _DAY_WORDS), key=len, reverse=True)
) + r")"
_MONTH_TOKEN = "|".join(sorted((re.escape(month) for month in _MONTHS), key=len, reverse=True))
_DATE_TOKEN = (
    rf"(?:\d{{4}}-\d{{2}}-\d{{2}}|today|tomorrow|tonight|next\s+week|"
    rf"(?:(?:next|this)\s+)?(?:{'|'.join(_WEEKDAYS)})|"
    rf"(?:{_MONTH_TOKEN})\.?\s+{_DAY_TOKEN}(?:,?\s+\d{{4}})?|"
    rf"(?:the\s+)?{_DAY_TOKEN}\s+(?:of\s+)?(?:{_MONTH_TOKEN})\.?(?:,?\s+\d{{4}})?)"
)
_DATE_PHRASE = re.compile(
    rf"(?<!\w)(?P<phrase>(?:(?:due|deadline)(?:\s+on)?|on|by|for)\s+)?"
    rf"(?P<date>{_DATE_TOKEN})(?!\w)",
    re.IGNORECASE,
)


def _day_number(day_text: str) -> int:
    normalized = day_text.casefold()
    if normalized in _DAY_WORDS:
        return _DAY_WORDS[normalized]
    return int(re.sub(r"(st|nd|rd|th)$", "", normalized))


def _month_number(month_text: str) -> int:
    return _MONTHS[month_text.rstrip(".").casefold()]


def _make_month_day(month: int, day: int, year: Optional[int], today: date) -> date:
    candidate_year = year or today.year
    while True:
        try:
            candidate = date(candidate_year, month, day)
        except ValueError:
            if year is not None:
                raise
            candidate_year += 1
            continue
        if year is not None or candidate >= today:
            return candidate
        candidate_year += 1


def resolve_calendar_date(value: str, today: Optional[date] = None) -> Optional[str]:
    """Resolve a spoken calendar date to an ISO date in UTC's calendar."""
    reference = today or datetime.now(timezone.utc).date()
    text = value.strip().casefold()
    text = re.sub(r"^(?:(?:due|deadline)(?:\s+on)?|on|by|for)\s+", "", text)

    if text in {"today", "tonight"}:
        return reference.isoformat()
    if text == "tomorrow":
        return (reference + timedelta(days=1)).isoformat()
    if text == "next week":
        return (reference + timedelta(days=7)).isoformat()

    weekday_match = re.fullmatch(r"(?:(?:next|this)\s+)?([a-z]+)", text)
    if weekday_match and weekday_match.group(1) in _WEEKDAYS:
        target = _WEEKDAYS[weekday_match.group(1)]
        days_ahead = (target - reference.weekday()) % 7 or 7
        return (reference + timedelta(days=days_ahead)).isoformat()

    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        pass

    year_match = re.search(r"\b(19|20)\d{2}\b", text)
    year = int(year_match.group()) if year_match else None
    date_text = re.sub(r",?\s*\b(19|20)\d{2}\b", "", text).strip()
    month_first = re.fullmatch(rf"({_MONTH_TOKEN})\.?\s+({_DAY_TOKEN})", date_text)
    day_first = re.fullmatch(rf"(?:the\s+)?({_DAY_TOKEN})\s+(?:of\s+)?({_MONTH_TOKEN})\.?", date_text)
    if month_first:
        month = _month_number(month_first.group(1))
        day = _day_number(month_first.group(2))
    elif day_first:
        day = _day_number(day_first.group(1))
        month = _month_number(day_first.group(2))
    else:
        return None

    try:
        return _make_month_day(month, day, year, reference).isoformat()
    except ValueError:
        return None


def extract_calendar_date(text: str, today: Optional[date] = None) -> tuple[str, Optional[str]]:
    match = _DATE_PHRASE.search(text)
    if match is None:
        return text.strip(" .,;:!?"), None

    resolved = resolve_calendar_date(match.group("date"), today)
    if resolved is None:
        return text.strip(" .,;:!?"), None
    title = f"{text[:match.start()]} {text[match.end():]}".strip(" .,;:!?")
    title = re.sub(r"\s+", " ", title)
    return title, resolved


def _normalize_date_value(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Date values must be strings")
    resolved = resolve_calendar_date(value)
    return resolved or value


def format_calendar_date(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    try:
        return date.fromisoformat(value).strftime("%B %d, %Y").replace(" 0", " ")
    except ValueError:
        return value


def _clean_item_title(title: str) -> str:
    title = re.sub(r"^about\s+my\s+", "", title.strip(), flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", title).strip(" .,;:!?")


def create_task(
    title: str,
    due_date: Optional[str] = None,
    priority: str = "medium",
    subject: str = "General",
    status: str = "pending",
    user_id: Optional[str] = None,
) -> dict[str, Any]:
    title, extracted_date = extract_calendar_date(title)
    title = _clean_item_title(title)
    if title:
        title = title[0].upper() + title[1:]
    normalized_status = normalize_task_status(status)
    created_at = datetime.now(timezone.utc).isoformat()
    task = {
        "id": str(uuid4()),
        "title": title,
        "subject": subject,
        "due_date": _normalize_date_value(due_date) if due_date is not None else extracted_date,
        "priority": normalize_task_priority(priority),
        "status": normalized_status,
        "created_at": created_at,
        "completed_on": created_at if normalized_status == "completed" else None,
    }
    if user_id and user_id != "local-user":
        task["user_id"] = user_id
    if use_supabase():
        if task["completed_on"] is None:
            task.pop("completed_on")
        try:
            result = supabase_request("POST", "tasks", json=task)
        except ValueError as error:
            detail = str(error).lower()
            missing_completion_column = (
                "completed_on" in detail
                and ("column" in detail or "schema cache" in detail)
            )
            if missing_completion_column:
                raise ValueError(
                    "The Supabase tasks table does not have a completed_on column. "
                    "Run backend/supabase_schema.sql to persist task completion dates."
                ) from error
            missing_subject_column = (
                "subject" in detail
                and ("column" in detail or "schema cache" in detail)
            )
            if not missing_subject_column:
                raise
            if subject != "General":
                raise ValueError(
                    "The Supabase tasks table does not have a subject column. "
                    "Run backend/supabase_schema.sql before saving custom task subjects."
                ) from error

            legacy_task = {key: value for key, value in task.items() if key != "subject"}
            result = supabase_request("POST", "tasks", json=legacy_task)
            if result:
                result[0].setdefault("subject", "General")
                return result[0]
            legacy_task["subject"] = "General"
            return legacy_task
        return result[0]
    initialize_database()
    with connect() as connection:
        connection.execute(
            "INSERT INTO tasks (id, user_id, title, subject, due_date, priority, status, created_at, completed_on) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                task["id"],
                task.get("user_id"),
                task["title"],
                task["subject"],
                task["due_date"],
                task["priority"],
                task["status"],
                task["created_at"],
                task["completed_on"],
            ),
        )
    return task


def get_tasks(user_id: Optional[str] = None) -> list[dict[str, Any]]:
    if use_supabase():
        if user_id == "local-user":
            return []
        params = {"select": "*", "order": "created_at.asc"}
        if user_id: params["user_id"] = f"eq.{user_id}"
        tasks = supabase_request("GET", "tasks", params=params)
        for task in tasks:
            task["priority"] = normalize_task_priority(task.get("priority"))
        return tasks
    if user_id == "local-user":
        user_id = None
    initialize_database()
    with connect() as connection:
        query = "SELECT * FROM tasks"
        params = ()
        if user_id:
            query += " WHERE user_id = ?"
            params = (user_id,)
        rows = connection.execute(query + " ORDER BY created_at", params).fetchall()
    return [
        {**row_to_dict(row), "priority": normalize_task_priority(row["priority"])}
        for row in rows
    ]


def complete_task(task_id: str, user_id: Optional[str] = None) -> dict[str, Any]:
    return update_task(task_id, {"status": "completed"}, user_id)


def update_task(task_id: str, fields: dict[str, Any], user_id: Optional[str] = None) -> dict[str, Any]:
    task_id = find_task_id(task_id, user_id) if user_id else find_task_id(task_id)
    allowed = {key: value for key, value in fields.items() if key in {"title", "subject", "due_date", "priority", "status"}}
    if "priority" in allowed:
        allowed["priority"] = normalize_task_priority(allowed["priority"])
    if "title" in allowed:
        title, extracted_date = extract_calendar_date(str(allowed["title"]))
        title = _clean_item_title(title)
        if title:
            title = title[0].upper() + title[1:]
        allowed["title"] = title
        if "due_date" not in allowed and extracted_date is not None:
            allowed["due_date"] = extracted_date
    if "due_date" in allowed:
        allowed["due_date"] = _normalize_date_value(allowed["due_date"])
    if "status" in allowed:
        allowed["status"] = normalize_task_status(allowed["status"])
    if not allowed:
        raise ValueError("No updatable task fields supplied")
    if use_supabase():
        params = {"id": f"eq.{task_id}"}
        if user_id:
            params["user_id"] = f"eq.{user_id}"
        if "status" in allowed:
            has_completion_column = True
            try:
                existing = supabase_request(
                    "GET",
                    "tasks",
                    params={**params, "select": "status,completed_on"},
                )
            except ValueError as error:
                if not is_missing_supabase_column(error, "completed_on"):
                    raise
                has_completion_column = False
                existing = supabase_request(
                    "GET",
                    "tasks",
                    params={**params, "select": "status"},
                )
            if not existing:
                raise ValueError(f"Task not found: {task_id}")
            current_status = normalize_task_status(str(existing[0].get("status", "pending")))
            if allowed["status"] == "completed" and current_status != "completed":
                if not has_completion_column:
                    raise ValueError(
                        "The Supabase tasks table does not have a completed_on column. "
                        "Run backend/supabase_schema.sql to persist task completion dates."
                    )
                allowed["completed_on"] = datetime.now(timezone.utc).isoformat()
            elif allowed["status"] != "completed" and has_completion_column:
                allowed["completed_on"] = None
        try:
            result = supabase_request("PATCH", "tasks", params=params, json=allowed)
        except ValueError as error:
            detail = str(error).lower()
            missing_subject_column = (
                "subject" in detail
                and ("column" in detail or "schema cache" in detail)
            )
            if not missing_subject_column or allowed.get("subject") != "General":
                raise

            legacy_fields = {key: value for key, value in allowed.items() if key != "subject"}
            legacy_params = {"id": f"eq.{task_id}"}
            if user_id: legacy_params["user_id"] = f"eq.{user_id}"
            result = supabase_request(
                "PATCH",
                "tasks",
                params=legacy_params,
                json=legacy_fields,
            )
            if result:
                result[0].setdefault("subject", "General")
                return result[0]
            raise ValueError(f"Task not found: {task_id}")
        if result:
            return result[0]
        raise ValueError(f"Task not found: {task_id}")
    initialize_database()
    with connect() as connection:
        condition = "id = ?" + (" AND user_id = ?" if user_id else "")
        values = (task_id, user_id) if user_id else (task_id,)
        existing = connection.execute(
            "SELECT status, completed_on FROM tasks WHERE " + condition,
            values,
        ).fetchone()
        if existing is None:
            raise ValueError(f"Task not found: {task_id}")
        if "status" in allowed:
            current_status = normalize_task_status(str(existing["status"]))
            if allowed["status"] == "completed" and current_status != "completed":
                allowed["completed_on"] = datetime.now(timezone.utc).isoformat()
            elif allowed["status"] != "completed":
                allowed["completed_on"] = None
        assignments = ", ".join(f"{key} = ?" for key in allowed)
        connection.execute(
            f"UPDATE tasks SET {assignments} WHERE {condition}",
            (*allowed.values(), *values),
        )
        row = connection.execute(
            "SELECT * FROM tasks WHERE " + condition,
            values,
        ).fetchone()
    if row is None:
        raise ValueError(f"Task not found: {task_id}")
    return row_to_dict(row)


def delete_task(task_id: str, user_id: Optional[str] = None) -> None:
    task_id = find_task_id(task_id, user_id) if user_id else find_task_id(task_id)
    if use_supabase():
        params = {"id": f"eq.{task_id}"}
        if user_id: params["user_id"] = f"eq.{user_id}"
        supabase_request("DELETE", "tasks", params=params)
        return
    initialize_database()
    with connect() as connection:
        connection.execute("DELETE FROM tasks WHERE id = ?" + (" AND user_id = ?" if user_id else ""), (task_id, user_id) if user_id else (task_id,))



def create_reminder(title: str, remind_at: Optional[str] = None, user_id: Optional[str] = None) -> dict[str, Any]:
    title, extracted_date = extract_calendar_date(title)
    title = _clean_item_title(title)
    reminder = {
        "id": str(uuid4()),
        "title": title,
        "remind_at": _normalize_date_value(remind_at) if remind_at is not None else extracted_date,
        "status": "pending",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    if user_id and user_id != "local-user":
        reminder["user_id"] = user_id
    if use_supabase():
        try:
            result = supabase_request("POST", "reminders", json=reminder)
        except ValueError as error:
            detail = str(error).lower()
            missing_status_column = (
                "status" in detail
                and ("column" in detail or "schema cache" in detail)
            )
            if not missing_status_column:
                raise

            legacy_reminder = {key: value for key, value in reminder.items() if key != "status"}
            result = supabase_request("POST", "reminders", json=legacy_reminder)
            if result:
                result[0].setdefault("status", "pending")
                return result[0]
            legacy_reminder["status"] = "pending"
            return legacy_reminder
        return result[0]
    initialize_database()
    with connect() as connection:
        connection.execute(
            "INSERT INTO reminders (id, user_id, title, remind_at, status, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (reminder["id"], reminder.get("user_id"), reminder["title"], reminder["remind_at"], reminder["status"], reminder["created_at"]),
        )
    return reminder


def complete_reminder(reminder_id: str, user_id: Optional[str] = None) -> dict[str, Any]:
    if use_supabase():
        result = supabase_request(
            "PATCH",
            "reminders",
            params={"id": f"eq.{reminder_id}", **({"user_id": f"eq.{user_id}"} if user_id else {})},
            json={"status": "completed"},
        )
        if result:
            return result[0]
        raise ValueError(f"Reminder not found: {reminder_id}")

    initialize_database()
    with connect() as connection:
        condition = "id = ?" + (" AND user_id = ?" if user_id else "")
        values = (reminder_id, user_id) if user_id else (reminder_id,)
        connection.execute("UPDATE reminders SET status = 'completed' WHERE " + condition, values)
        row = connection.execute(
            "SELECT * FROM reminders WHERE " + condition,
            values,
        ).fetchone()
    if row is None:
        raise ValueError(f"Reminder not found: {reminder_id}")
    return row_to_dict(row)


def delete_reminder(reminder_id: str, user_id: Optional[str] = None) -> None:
    if use_supabase():
        result = supabase_request(
            "DELETE",
            "reminders",
            params={"id": f"eq.{reminder_id}", "select": "id", **({"user_id": f"eq.{user_id}"} if user_id else {})},
        )
        if not result:
            raise ValueError(f"Reminder not found: {reminder_id}")
        return

    initialize_database()
    with connect() as connection:
        condition = "id = ?" + (" AND user_id = ?" if user_id else "")
        values = (reminder_id, user_id) if user_id else (reminder_id,)
        cursor = connection.execute("DELETE FROM reminders WHERE " + condition, values)
        if cursor.rowcount == 0:
            raise ValueError(f"Reminder not found: {reminder_id}")
    if cursor.rowcount == 0:
        raise ValueError(f"Reminder not found: {reminder_id}")


def get_schedule(user_id: Optional[str] = None) -> list[dict[str, Any]]:
    if use_supabase():
        if user_id == "local-user":
            return []
        params = {"select": "*", "order": "created_at.asc"}
        if user_id: params["user_id"] = f"eq.{user_id}"
        return supabase_request("GET", "reminders", params=params)
    if user_id == "local-user":
        user_id = None
    initialize_database()
    with connect() as connection:
        query = "SELECT * FROM reminders"
        params = ()
        if user_id:
            query += " WHERE user_id = ?"
            params = (user_id,)
        rows = connection.execute(query + " ORDER BY created_at", params).fetchall()
    return [row_to_dict(row) for row in rows]


TOOL_HANDLERS = {
    "create_task": create_task,
    "get_tasks": get_tasks,
    "complete_task": complete_task,
    "update_task": update_task,
    "delete_task": delete_task,
    "create_reminder": create_reminder,
    "get_schedule": get_schedule,
    "complete_reminder": complete_reminder,
    "delete_reminder": delete_reminder,
}


def call_tool(name: str, arguments: dict[str, Any], user_id: Optional[str] = None) -> Any:
    handler = TOOL_HANDLERS.get(name)
    if handler is None:
        raise ValueError(f"Unknown tool: {name}")
    tool_arguments = dict(arguments)
    effective_user_id = None if user_id == "local-user" else user_id
    if effective_user_id and name in TOOL_HANDLERS:
        tool_arguments["user_id"] = effective_user_id
    return handler(**tool_arguments)


def find_task_id(search_term: str, user_id: Optional[str] = None) -> str:
    term = search_term.strip().lower()
    if not term:
        return search_term
    tasks = get_tasks(user_id)
    for task in tasks:
        if task.get("id", "").lower() == term:
            return task["id"]
    for task in tasks:
        if task.get("title", "").lower() == term:
            return task["id"]
    for task in tasks:
        if term in task.get("title", "").lower() or task.get("title", "").lower() in term:
            return task["id"]
    return search_term


def interpret_command(text: str) -> Optional[tuple[str, dict[str, Any]]]:
    if not text:
        return None

    # Clean text and handle common transcription artifacts (commas, colons, trailing periods)
    cleaned = text.strip()
    normalized = " ".join(cleaned.lower().split())

    # Reminder creation must precede task creation so "remind me to" is not a task.
    reminder_pattern = (
        r"^(can\s+you\s+|could\s+you\s+|please\s+)?"
        r"(remind\s+me(?:\s+to)?|create\s+(a\s+)?reminder|add\s+(a\s+)?reminder|set\s+(a\s+)?reminder)"
        r"[,:\-\s]+\s*"
    )
    if re.search(reminder_pattern, normalized):
        title = re.sub(reminder_pattern, "", cleaned, flags=re.IGNORECASE).strip(".,;:!? ")
        title = re.sub(r"^(?:to|for)\s+", "", title, flags=re.IGNORECASE)
        title, remind_at = extract_calendar_date(title)
        title = _clean_item_title(title)
        if title:
            return "create_reminder", {"title": title, "remind_at": remind_at}

    # Task Creation
    create_pattern = (
        r"^(?:(?:can\s+you\s+|could\s+you\s+|please\s+)?"
        r"(add\s+(a\s+)?tasks?(\s+to)?|create\s+(a\s+)?tasks?(\s+to)?|new\s+tasks?(\s+to)?|"
        r"set\s+up|remember\s+to|i\s+need\s+to|put\s+on\s+my\s+task\s+list|"
        r"make\s+a\s+task|schedule\s+tasks?|todo)|i(?:['’]ve| have)\s+set\s+up)"
        r"[,:\-\s]+\s*"
    )
    if re.search(create_pattern, normalized):
        title = re.sub(create_pattern, "", cleaned, flags=re.IGNORECASE).strip(".,;:!? ")
        title = re.sub(r"^(?:a|the)\s+", "", title, flags=re.IGNORECASE)
        title = re.sub(r"^tasks?\s+(?:to\s+)?", "", title, flags=re.IGNORECASE)
        title, due_date = extract_calendar_date(title)
        title = _clean_item_title(title)
        if title:
            return "create_task", {"title": title, "due_date": due_date}

    # Task Completion
    complete_pattern = (
        r"^(can\s+you\s+|could\s+you\s+|please\s+)?"
        r"(complete\s+task|finish\s+task|done\s+with\s+task|check\s+off\s+task|mark\s+task)"
        r"[,:\-\s]+\s*"
    )
    if re.search(complete_pattern, normalized):
        raw_target = re.sub(complete_pattern, "", cleaned, flags=re.IGNORECASE).strip(".,;:!? ")
        raw_target = re.sub(r"\s+(as\s+)?(completed|done)$", "", raw_target, flags=re.IGNORECASE).strip(".,;:!? ")
        if raw_target:
            target_id = find_task_id(raw_target)
            return "complete_task", {"task_id": target_id}

    # Task Deletion
    delete_pattern = (
        r"^(can\s+you\s+|could\s+you\s+|please\s+)?"
        r"(delete\s+task|remove\s+task|cancel\s+task)"
        r"[,:\-\s]+\s*"
    )
    if re.search(delete_pattern, normalized):
        raw_target = re.sub(delete_pattern, "", cleaned, flags=re.IGNORECASE).strip(".,;:!? ")
        if raw_target:
            target_id = find_task_id(raw_target)
            return "delete_task", {"task_id": target_id}

    # Task Listing / Retrieval
    clean_no_punc = normalized.strip(".,;:!? ")
    if (
        clean_no_punc in {"show my tasks", "list my tasks", "what are my tasks", "show tasks", "list tasks", "get tasks", "get my tasks", "check my tasks", "view tasks", "my tasks", "what tasks do i have", "display tasks"}
        or re.match(r"^(can\s+you\s+|could\s+you\s+|please\s+)?(show|list|view|check|get|display)\s+(my\s+)?tasks$", clean_no_punc)
    ):
        return "get_tasks", {}

    # Schedule / Reminders Retrieval
    if (
        clean_no_punc in {"show my schedule", "show my reminders", "what is my schedule", "show schedule", "list schedule", "view schedule"}
        or re.match(r"^(can\s+you\s+|could\s+you\s+|please\s+)?(show|list|view|check|get|display)\s+(my\s+)?(schedule|reminders)$", clean_no_punc)
    ):
        return "get_schedule", {}

    return None
