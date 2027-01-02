import os
import re
import json
import sqlite3
import httpx
import calendar
from threading import Lock
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

DEFAULT_SPEAKER_VOLUME = 100
DEFAULT_TTS_VOICE = "en_US-hfc_female-medium.onnx"
DEFAULT_TTS_RATE = "normal"
DEFAULT_STT_MODEL = "base.en"
STT_MODELS = frozenset({"azure", "small.en", "base.en"})
TTS_RATES = {"slow", "normal", "fast"}
TASK_PRIORITIES = {"low", "medium", "high"}
MIN_XP_SESSION_MINUTES = 10
TASK_XP_REWARD = 10
DAILY_TASK_XP_CAP = 150
_DATABASE_INIT_LOCK = Lock()
_INITIALIZED_DATABASE_PATHS: set[str] = set()
ACHIEVEMENT_DEFINITIONS = (
    {"id": "ach_1", "name": "First Study", "description": "Complete your first eligible study session.", "xpReward": 50, "icon": "🎓"},
    {"id": "ach_2", "name": "Task Crusher", "description": "Complete 5 tasks in total.", "xpReward": 100, "icon": "⚡"},
    {"id": "ach_3", "name": "Deep Focus", "description": "Complete one 30-minute focus session.", "xpReward": 75, "icon": "🧠"},
    {"id": "ach_4", "name": "Streak Master", "description": "Maintain a 5-day study streak.", "xpReward": 150, "icon": "🔥"},
    {"id": "ach_5", "name": "Deadline Crusher", "description": "Complete 3 tasks before their due date.", "xpReward": 100, "icon": "🎯"},
)
QUEST_DEFINITIONS = (
    {"id": "q_1", "title": "Complete 2 tasks today", "period": "daily", "target": 2, "xpReward": 25},
    {"id": "q_2", "title": "Study for 25 minutes today", "period": "daily", "target": 25, "xpReward": 35},
    {"id": "q_3", "title": "Complete 5 tasks this week", "period": "weekly", "target": 5, "xpReward": 20},
)
MANILA = ZoneInfo("Asia/Manila")


class NotFoundError(ValueError):
    status_code = 404


class ConflictError(ValueError):
    status_code = 409


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def manila_today(now: Optional[datetime] = None) -> date:
    instant = now or datetime.now(timezone.utc)
    return instant.astimezone(MANILA).date()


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
    return {
        "user_id": user_id,
        "chip_uid": normalized_uid,
        "created_at": record["created_at"],
    }


def verify_chip(chip_uid: str) -> Optional[str]:
    normalized_uid = normalize_chip_uid(chip_uid)
    if use_supabase():
        result = supabase_request("GET", "chip_credentials", params={"chip_uid": f"eq.{normalized_uid}", "select": "user_id"})
        return result[0]["user_id"] if result else None
    initialize_database()
    with connect() as connection:
        row = connection.execute("SELECT user_id FROM chip_credentials WHERE chip_uid = ?", (normalized_uid,)).fetchone()
    return row["user_id"] if row else None


def get_enrolled_chip(user_id: str) -> Optional[dict[str, Any]]:
    if use_supabase():
        records = supabase_request(
            "GET",
            "chip_credentials",
            params={"user_id": f"eq.{user_id}", "select": "user_id,chip_uid,created_at"},
        )
        return records[0] if records else None
    initialize_database()
    with connect() as connection:
        row = connection.execute(
            "SELECT user_id, chip_uid, created_at FROM chip_credentials WHERE user_id = ?",
            (user_id,),
        ).fetchone()
    return dict(row) if row else None


def unlink_chip(user_id: str, chip_uid: str) -> bool:
    if use_supabase():
        deleted = supabase_request(
            "DELETE",
            "chip_credentials",
            params={
                "user_id": f"eq.{user_id}",
                "chip_uid": f"eq.{chip_uid}",
                "select": "user_id",
            },
        )
        return bool(deleted)
    initialize_database()
    with connect() as connection:
        cursor = connection.execute(
            "DELETE FROM chip_credentials WHERE user_id = ? AND chip_uid = ?",
            (user_id, chip_uid),
        )
    return cursor.rowcount > 0


def supabase_request(method: str, table: str, **kwargs: Any) -> list[dict[str, Any]]:
    url = f"{os.environ['SUPABASE_URL'].rstrip('/')}/rest/v1/{table}"
    headers = {
        "apikey": os.environ["SUPABASE_KEY"],
        "Authorization": f"Bearer {os.environ['SUPABASE_KEY']}",
        "Content-Type": "application/json",
        "Prefer": "return=representation",
    }
    headers.update(kwargs.pop("extra_headers", {}))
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
    path = str(database_path().resolve())
    if path in _INITIALIZED_DATABASE_PATHS:
        return
    with _DATABASE_INIT_LOCK:
        if path in _INITIALIZED_DATABASE_PATHS:
            return
        _initialize_database_schema()
        _INITIALIZED_DATABASE_PATHS.add(path)


def _initialize_database_schema() -> None:
    with connect() as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY,
                user_id TEXT,
                title TEXT NOT NULL,
                subject TEXT NOT NULL DEFAULT 'General',
                subject_id TEXT,
                notes TEXT NOT NULL DEFAULT '',
                due_date TEXT,
                priority TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                completed_on TEXT
            );
            CREATE TABLE IF NOT EXISTS subjects (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                name TEXT NOT NULL CHECK (length(trim(name)) BETWEEN 1 AND 60),
                archived_at TEXT,
                created_at TEXT NOT NULL,
                UNIQUE (id, user_id)
            );
            CREATE TABLE IF NOT EXISTS study_sessions (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                subject_id TEXT NOT NULL,
                task_id TEXT,
                started_at TEXT NOT NULL,
                ended_at TEXT,
                duration_minutes INTEGER NOT NULL DEFAULT 25 CHECK (duration_minutes BETWEEN 1 AND 240),
                paused_at TEXT,
                paused_seconds INTEGER NOT NULL DEFAULT 0 CHECK (paused_seconds >= 0),
                minutes INTEGER CHECK (minutes BETWEEN 1 AND 240),
                pomodoro INTEGER NOT NULL DEFAULT 0 CHECK (pomodoro IN (0, 1)),
                source TEXT NOT NULL DEFAULT 'web' CHECK (source IN ('web', 'voice', 'device')),
                CHECK ((ended_at IS NULL) = (minutes IS NULL)),
                CHECK (ended_at IS NULL OR ended_at > started_at)
            );
            CREATE TABLE IF NOT EXISTS xp_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                source_type TEXT NOT NULL CHECK (source_type IN ('task', 'session', 'quest', 'achievement', 'legacy')),
                source_id TEXT NOT NULL,
                amount INTEGER NOT NULL CHECK (amount >= 0),
                created_at TEXT NOT NULL,
                UNIQUE (user_id, source_type, source_id)
            );
            CREATE TABLE IF NOT EXISTS gamification_state (
                user_id TEXT PRIMARY KEY,
                streak INTEGER NOT NULL DEFAULT 0 CHECK (streak >= 0),
                last_study_date TEXT,
                achievements_json TEXT NOT NULL DEFAULT '[]',
                quests_json TEXT NOT NULL DEFAULT '[]',
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS app_schema_migrations (
                migration_id TEXT PRIMARY KEY,
                applied_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS reminders (
                id TEXT PRIMARY KEY,
                user_id TEXT,
                title TEXT NOT NULL,
                remind_at TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS push_subscriptions (
                endpoint TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                subscription_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS push_preferences (
                user_id TEXT PRIMARY KEY,
                preferences_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS push_notification_deliveries (
                user_id TEXT NOT NULL,
                notification_key TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (user_id, notification_key)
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
                stt_model TEXT NOT NULL DEFAULT 'base.en'
                    CHECK (stt_model IN ('azure', 'small.en', 'base.en')),
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chip_credentials (
                user_id TEXT PRIMARY KEY,
                chip_uid TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL
            );
            CREATE UNIQUE INDEX IF NOT EXISTS subjects_user_name_key
                ON subjects (user_id, lower(trim(name)));
            CREATE UNIQUE INDEX IF NOT EXISTS one_open_session_per_user
                ON study_sessions (user_id) WHERE ended_at IS NULL;
            CREATE INDEX IF NOT EXISTS study_sessions_user_time
                ON study_sessions (user_id, started_at DESC);
            CREATE TRIGGER IF NOT EXISTS subjects_sync_task_names
            AFTER UPDATE OF name ON subjects
            BEGIN
                UPDATE tasks SET subject = NEW.name WHERE subject_id = NEW.id;
            END;
            """
        )
        for table, column in (("tasks", "user_id"), ("reminders", "user_id"), ("conversation_memory", "user_id")):
            columns = {row["name"] for row in connection.execute(f"PRAGMA table_info({table})").fetchall()}
            if column not in columns:
                connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS tasks_id_user_key ON tasks (id, user_id)"
        )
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
        if "stt_model" not in preference_columns:
            connection.execute(
                "ALTER TABLE user_preferences ADD COLUMN stt_model TEXT NOT NULL "
                "DEFAULT 'base.en' CHECK (stt_model IN ('azure', 'small.en', 'base.en'))"
            )
        preference_schema = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'user_preferences'"
        ).fetchone()["sql"]
        if "'azure'" not in preference_schema or "'sherpa'" in preference_schema:
            migrated_stt_model = (
                "CASE WHEN stt_model = 'sherpa' THEN 'base.en' ELSE stt_model END"
            )
            connection.execute(
                """
                CREATE TABLE user_preferences_new (
                    user_id TEXT PRIMARY KEY,
                    speaker_volume INTEGER NOT NULL DEFAULT 100
                        CHECK (speaker_volume BETWEEN 0 AND 100),
                    tts_voice TEXT NOT NULL DEFAULT 'en_US-hfc_female-medium.onnx',
                    tts_rate TEXT NOT NULL DEFAULT 'normal'
                        CHECK (tts_rate IN ('slow', 'normal', 'fast')),
                    stt_provider TEXT NOT NULL DEFAULT 'local',
                    stt_model TEXT NOT NULL DEFAULT 'base.en'
                        CHECK (stt_model IN ('azure', 'small.en', 'base.en')),
                    updated_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                f"""
                INSERT INTO user_preferences_new (
                    user_id, speaker_volume, tts_voice, tts_rate,
                    stt_provider, stt_model, updated_at
                )
                SELECT user_id, speaker_volume, tts_voice, tts_rate,
                    stt_provider, {migrated_stt_model}, updated_at
                FROM user_preferences
                """
            )
            connection.execute("DROP TABLE user_preferences")
            connection.execute(
                "ALTER TABLE user_preferences_new RENAME TO user_preferences"
            )
        connection.execute(
            "UPDATE user_preferences SET stt_model = 'base.en' WHERE stt_model = 'sherpa'"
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
        if "subject_id" not in task_columns:
            connection.execute("ALTER TABLE tasks ADD COLUMN subject_id TEXT")
        if "notes" not in task_columns:
            connection.execute("ALTER TABLE tasks ADD COLUMN notes TEXT NOT NULL DEFAULT ''")
        xp_schema = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'xp_events'"
        ).fetchone()["sql"]
        needs_xp_table_upgrade = "quest" not in xp_schema or "amount >= 0" not in xp_schema
        needs_xp_data_migration = not connection.execute(
            "SELECT 1 FROM app_schema_migrations WHERE migration_id = '002_xp_sources'"
        ).fetchone()
        if needs_xp_table_upgrade or needs_xp_data_migration:
            connection.execute("DROP TRIGGER IF EXISTS tasks_award_xp_on_insert")
            connection.execute("DROP TRIGGER IF EXISTS tasks_award_xp_on_complete")
            connection.execute("DROP TRIGGER IF EXISTS sessions_award_xp_on_stop")
        if needs_xp_table_upgrade:
            connection.execute("ALTER TABLE xp_events RENAME TO xp_events_legacy_schema")
            connection.execute(
                """
                CREATE TABLE xp_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    source_type TEXT NOT NULL
                        CHECK (source_type IN ('task', 'session', 'quest', 'achievement', 'legacy')),
                    source_id TEXT NOT NULL,
                    amount INTEGER NOT NULL CHECK (amount >= 0),
                    created_at TEXT NOT NULL,
                    UNIQUE (user_id, source_type, source_id)
                )
                """
            )
            connection.execute(
                """
                INSERT INTO xp_events (user_id, source_type, source_id, amount, created_at)
                SELECT user_id, source_type, source_id, amount, created_at
                  FROM xp_events_legacy_schema
                """
            )
            connection.execute("DROP TABLE xp_events_legacy_schema")
        if needs_xp_data_migration:
            connection.execute(
                """
                UPDATE xp_events SET amount = 0
                 WHERE source_type IN ('task', 'session', 'quest', 'achievement')
                """
            )
            connection.execute(
                """
                INSERT OR IGNORE INTO xp_events (user_id, source_type, source_id, amount, created_at)
                SELECT coalesce(user_id, 'local-user'), 'task', id, 0, coalesce(created_at, ?)
                  FROM tasks WHERE status = 'completed'
                """,
                (utc_now().isoformat(),),
            )
            connection.execute(
                """
                INSERT OR IGNORE INTO xp_events (user_id, source_type, source_id, amount, created_at)
                SELECT user_id, 'session', id, 0, coalesce(ended_at, ?)
                  FROM study_sessions WHERE ended_at IS NOT NULL
                """,
                (utc_now().isoformat(),),
            )
            for progress_row in connection.execute(
                "SELECT user_id, progress_json FROM study_progress"
            ).fetchall():
                progress = json.loads(progress_row["progress_json"])
                user_id = progress_row["user_id"]
                legacy_xp = progress.get("xp", 0)
                if isinstance(legacy_xp, (int, float)) and legacy_xp > 0:
                    connection.execute(
                        """
                        INSERT OR IGNORE INTO xp_events
                            (user_id, source_type, source_id, amount, created_at)
                        VALUES (?, 'legacy', 'v1', ?, ?)
                        """,
                        (user_id, int(legacy_xp), utc_now().isoformat()),
                    )
                achievements = progress.get("achievements")
                if not isinstance(achievements, list):
                    achievements = []
                last_study_date = progress.get("lastStudyDate")
                if not isinstance(last_study_date, str):
                    last_study_date = None
                connection.execute(
                    """
                    INSERT OR IGNORE INTO gamification_state
                        (user_id, streak, last_study_date, achievements_json, quests_json, updated_at)
                    VALUES (?, ?, ?, ?, '[]', ?)
                    """,
                    (
                        user_id,
                        max(0, int(progress.get("streak", 0) or 0)),
                        last_study_date,
                        json.dumps(achievements),
                        utc_now().isoformat(),
                    ),
                )
                for achievement in achievements:
                    if isinstance(achievement, dict) and achievement.get("unlocked") and achievement.get("id"):
                        connection.execute(
                            """
                            INSERT OR IGNORE INTO xp_events
                                (user_id, source_type, source_id, amount, created_at)
                            VALUES (?, 'achievement', ?, 0, ?)
                            """,
                            (user_id, achievement["id"], utc_now().isoformat()),
                        )
            connection.execute(
                "INSERT INTO app_schema_migrations (migration_id, applied_at) VALUES (?, ?)",
                ("002_xp_sources", utc_now().isoformat()),
            )
        connection.executescript(
            """
            CREATE TRIGGER IF NOT EXISTS tasks_award_xp_on_insert
            AFTER INSERT ON tasks
            WHEN NEW.status = 'completed'
            BEGIN
                INSERT OR IGNORE INTO xp_events (user_id, source_type, source_id, amount, created_at)
                VALUES (
                    coalesce(NEW.user_id, 'local-user'),
                    'task',
                    NEW.id,
                    max(0, min(10, 150 - coalesce((
                        SELECT sum(amount) FROM xp_events
                         WHERE user_id = coalesce(NEW.user_id, 'local-user')
                           AND source_type = 'task'
                           AND date(created_at, '+8 hours') = date('now', '+8 hours')
                    ), 0))),
                    strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')
                );
            END;
            CREATE TRIGGER IF NOT EXISTS tasks_award_xp_on_complete
            AFTER UPDATE OF status ON tasks
            WHEN NEW.status = 'completed'
            BEGIN
                INSERT OR IGNORE INTO xp_events (user_id, source_type, source_id, amount, created_at)
                VALUES (
                    coalesce(NEW.user_id, 'local-user'),
                    'task',
                    NEW.id,
                    max(0, min(10, 150 - coalesce((
                        SELECT sum(amount) FROM xp_events
                         WHERE user_id = coalesce(NEW.user_id, 'local-user')
                           AND source_type = 'task'
                           AND date(created_at, '+8 hours') = date('now', '+8 hours')
                    ), 0))),
                    strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')
                );
            END;
            CREATE TRIGGER IF NOT EXISTS sessions_award_xp_on_stop
            AFTER UPDATE OF ended_at ON study_sessions
            WHEN NEW.ended_at IS NOT NULL AND OLD.ended_at IS NULL
            BEGIN
                INSERT OR IGNORE INTO xp_events (user_id, source_type, source_id, amount, created_at)
                VALUES (
                    NEW.user_id,
                    'session',
                    NEW.id,
                    CASE
                        WHEN min(
                            NEW.duration_minutes * 60,
                            max(0, (julianday(NEW.ended_at) - julianday(NEW.started_at)) * 86400
                                - coalesce(NEW.paused_seconds, 0))
                        ) >= 600
                        THEN 25 + CAST(NEW.minutes / 2 AS INTEGER)
                        ELSE 0
                    END,
                    NEW.ended_at
                );
            END;
            """
        )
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
        study_session_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(study_sessions)").fetchall()
        }
        if "pomodoro" not in study_session_columns:
            connection.execute(
                "ALTER TABLE study_sessions ADD COLUMN pomodoro INTEGER NOT NULL DEFAULT 0 "
                "CHECK (pomodoro IN (0, 1))"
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
        "stt_model": DEFAULT_STT_MODEL,
    }
    if use_supabase() and user_id != "local-user":
        columns = ["speaker_volume", "tts_voice", "tts_rate", "stt_model"]
        while True:
            try:
                result = supabase_request(
                    "GET",
                    "user_preferences",
                    params={
                        "user_id": f"eq.{user_id}",
                        "select": ",".join(columns),
                    },
                )
                break
            except ValueError as error:
                missing_column = next(
                    (
                        column
                        for column in ("stt_model", "tts_rate")
                        if column in columns and is_missing_supabase_column(error, column)
                    ),
                    None,
                )
                if missing_column is None:
                    raise
                columns.remove(missing_column)
        if not result:
            return defaults
        return {
            "speaker_volume": int(result[0]["speaker_volume"]),
            "tts_voice": result[0]["tts_voice"],
            "tts_rate": result[0].get("tts_rate", DEFAULT_TTS_RATE),
            "stt_model": result[0].get("stt_model", DEFAULT_STT_MODEL),
        }

    initialize_database()
    with connect() as connection:
        row = connection.execute(
            "SELECT speaker_volume, tts_voice, tts_rate, stt_model "
            "FROM user_preferences WHERE user_id = ?",
            (user_id,),
        ).fetchone()
    if not row:
        return defaults
    return {
        "speaker_volume": int(row["speaker_volume"]),
        "tts_voice": row["tts_voice"],
        "tts_rate": row["tts_rate"],
        "stt_model": row["stt_model"],
    }


def save_audio_settings(user_id: str, updates: dict[str, Any]) -> dict[str, Any]:
    valid_fields = {"speaker_volume", "tts_voice", "tts_rate", "stt_model"}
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
    if "stt_model" in updates and (
        not isinstance(updates["stt_model"], str)
        or updates["stt_model"] not in STT_MODELS
    ):
        raise ValueError("Select an available speech recognition model.")
    if use_supabase() and user_id != "local-user":
        columns = ["speaker_volume", "tts_voice", "tts_rate", "stt_model"]
        missing_columns = set()
        while True:
            try:
                existing = supabase_request(
                    "GET",
                    "user_preferences",
                    params={
                        "user_id": f"eq.{user_id}",
                        "select": ",".join(columns),
                    },
                )
                break
            except ValueError as error:
                missing_column = next(
                    (
                        column
                        for column in ("stt_model", "tts_rate")
                        if column in columns and is_missing_supabase_column(error, column)
                    ),
                    None,
                )
                if missing_column is None:
                    raise
                if missing_column in updates:
                    if missing_column == "stt_model":
                        message = (
                            "Apply backend/supabase_schema.sql before saving the speech recognition model."
                        )
                    else:
                        message = (
                            "Apply backend/supabase_schema.sql before saving Azure speech speed."
                        )
                    raise ValueError(message) from error
                columns.remove(missing_column)
                missing_columns.add(missing_column)
        current_settings = (
            {
                "speaker_volume": int(existing[0]["speaker_volume"]),
                "tts_voice": existing[0]["tts_voice"],
                "tts_rate": existing[0].get("tts_rate", DEFAULT_TTS_RATE),
                "stt_model": existing[0].get("stt_model", DEFAULT_STT_MODEL),
            }
            if existing
            else {
                "speaker_volume": DEFAULT_SPEAKER_VOLUME,
                "tts_voice": DEFAULT_TTS_VOICE,
                "tts_rate": DEFAULT_TTS_RATE,
                "stt_model": DEFAULT_STT_MODEL,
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
            for column in missing_columns:
                new_settings.pop(column)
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
                user_id, speaker_volume, tts_voice, tts_rate, stt_model, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                speaker_volume = excluded.speaker_volume,
                tts_voice = excluded.tts_voice,
                tts_rate = excluded.tts_rate,
                stt_model = excluded.stt_model,
                updated_at = excluded.updated_at
            """,
            (
                user_id,
                settings["speaker_volume"],
                settings["tts_voice"],
                settings["tts_rate"],
                settings["stt_model"],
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


def save_study_progress(
    user_id: str,
    progress: dict[str, Any],
    preserve_internal: bool = False,
) -> dict[str, Any]:
    existing_progress = get_study_progress(user_id) or {}
    internal_progress = {
        key: value
        for key, value in existing_progress.items()
        if key.startswith("_")
    }
    if preserve_internal:
        internal_progress.update({
            key: value for key, value in progress.items() if key.startswith("_")
        })
    clean_progress = {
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
    clean_progress.update(internal_progress)
    if use_supabase():
        if user_id == "local-user":
            return clean_progress
        record = {"user_id": user_id, "progress": clean_progress}
        updated = supabase_request(
            "PATCH",
            "study_progress",
            params={"user_id": f"eq.{user_id}"},
            json={"progress": clean_progress, "updated_at": utc_now().isoformat()},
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
            (user_id, json.dumps(clean_progress), utc_now().isoformat()),
        )
    return clean_progress


def _default_gamification_state() -> dict[str, Any]:
    return {
        "streak": 0,
        "last_study_date": None,
        "achievements": [{**item, "unlocked": False} for item in ACHIEVEMENT_DEFINITIONS],
        "quests": [],
    }


def _decode_json_value(value: Any, fallback: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return fallback
    return value if value is not None else fallback


def _get_gamification_state(user_id: str) -> dict[str, Any]:
    if not user_id:
        raise ValueError("An authenticated user is required for gamification.")
    if use_supabase():
        rows = supabase_request(
            "GET",
            "gamification_state",
            params={"user_id": f"eq.{user_id}", "select": "*", "limit": "1"},
        )
        if not rows:
            state = _default_gamification_state()
            try:
                rows = supabase_request(
                    "POST",
                    "gamification_state",
                    json={
                        "user_id": user_id,
                        "streak": 0,
                        "last_study_date": None,
                        "achievements": state["achievements"],
                        "quests": [],
                        "updated_at": utc_now().isoformat(),
                    },
                )
            except ValueError as error:
                if "HTTP 409" not in str(error):
                    raise
                rows = supabase_request(
                    "GET",
                    "gamification_state",
                    params={"user_id": f"eq.{user_id}", "select": "*", "limit": "1"},
                )
            if not rows:
                raise ValueError("Could not initialize the user's gamification state.")
        row = rows[0]
    else:
        initialize_database()
        with connect() as connection:
            row = connection.execute(
                "SELECT * FROM gamification_state WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            if row is None:
                state = _default_gamification_state()
                connection.execute(
                    """
                    INSERT INTO gamification_state
                        (user_id, streak, last_study_date, achievements_json, quests_json, updated_at)
                    VALUES (?, 0, NULL, ?, '[]', ?)
                    """,
                    (user_id, json.dumps(state["achievements"]), utc_now().isoformat()),
                )
                row = connection.execute(
                    "SELECT * FROM gamification_state WHERE user_id = ?",
                    (user_id,),
                ).fetchone()
        row = dict(row)
    return {
        "streak": max(0, int(row.get("streak") or 0)),
        "last_study_date": row.get("last_study_date"),
        "achievements": _decode_json_value(
            row.get("achievements", row.get("achievements_json")),
            _default_gamification_state()["achievements"],
        ),
        "quests": _decode_json_value(
            row.get("quests", row.get("quests_json")),
            [],
        ),
    }


def _save_gamification_state(user_id: str, state: dict[str, Any]) -> None:
    updated_at = utc_now().isoformat()
    fields = {
        "streak": max(0, int(state.get("streak") or 0)),
        "last_study_date": state.get("last_study_date"),
        "achievements": state.get("achievements") or [],
        "quests": state.get("quests") or [],
        "updated_at": updated_at,
    }
    if use_supabase():
        updated = supabase_request(
            "PATCH",
            "gamification_state",
            params={"user_id": f"eq.{user_id}"},
            json=fields,
        )
        if not updated:
            raise ValueError("Could not save the user's gamification state.")
        return
    initialize_database()
    with connect() as connection:
        connection.execute(
            """
            INSERT INTO gamification_state
                (user_id, streak, last_study_date, achievements_json, quests_json, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                streak = excluded.streak,
                last_study_date = excluded.last_study_date,
                achievements_json = excluded.achievements_json,
                quests_json = excluded.quests_json,
                updated_at = excluded.updated_at
            """,
            (
                user_id,
                fields["streak"],
                fields["last_study_date"],
                json.dumps(fields["achievements"]),
                json.dumps(fields["quests"]),
                updated_at,
            ),
        )


def _xp_event_exists(user_id: str, source_type: str, source_id: str) -> bool:
    if use_supabase():
        return bool(
            supabase_request(
                "GET",
                "xp_events",
                params={
                    "user_id": f"eq.{user_id}",
                    "source_type": f"eq.{source_type}",
                    "source_id": f"eq.{source_id}",
                    "select": "id",
                    "limit": "1",
                },
            )
        )
    initialize_database()
    with connect() as connection:
        return connection.execute(
            """
            SELECT 1 FROM xp_events
             WHERE user_id = ? AND source_type = ? AND source_id = ?
            """,
            (user_id, source_type, source_id),
        ).fetchone() is not None


def _award_xp_event(
    user_id: str,
    source_type: str,
    source_id: str,
    amount: int,
) -> bool:
    if amount < 0:
        raise ValueError("XP award amounts cannot be negative.")
    record = {
        "user_id": user_id,
        "source_type": source_type,
        "source_id": source_id,
        "amount": amount,
        "created_at": utc_now().isoformat(),
    }
    if use_supabase():
        if _xp_event_exists(user_id, source_type, source_id):
            return False
        try:
            return bool(supabase_request("POST", "xp_events", json=record))
        except ValueError as error:
            detail = str(error).lower()
            if "http 409" in detail or "23505" in detail or "duplicate key" in detail:
                return False
            raise
    initialize_database()
    with connect() as connection:
        cursor = connection.execute(
            """
            INSERT OR IGNORE INTO xp_events
                (user_id, source_type, source_id, amount, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (user_id, source_type, source_id, amount, record["created_at"]),
        )
        return cursor.rowcount == 1


def _get_xp_total(user_id: str) -> int:
    if use_supabase():
        total = 0
        offset = 0
        page_size = 1000
        while True:
            rows = supabase_request(
                "GET",
                "xp_events",
                params={
                    "user_id": f"eq.{user_id}",
                    "select": "amount",
                    "order": "id.asc",
                },
                extra_headers={"Range": f"{offset}-{offset + page_size - 1}"},
            )
            total += sum(int(row.get("amount") or 0) for row in rows)
            if len(rows) < page_size:
                return total
            offset += page_size
    initialize_database()
    with connect() as connection:
        row = connection.execute(
            "SELECT coalesce(sum(amount), 0) AS total FROM xp_events WHERE user_id = ?",
            (user_id,),
        ).fetchone()
    return int(row["total"] or 0)


def _active_session_seconds(session: dict[str, Any]) -> int:
    try:
        elapsed = (_parse_timestamp(session["ended_at"]) - _parse_timestamp(session["started_at"])).total_seconds()
    except (KeyError, TypeError, ValueError):
        return 0
    active_seconds = max(0, int(elapsed) - int(session.get("paused_seconds") or 0))
    duration_minutes = int(session.get("duration_minutes") or 0)
    if duration_minutes:
        active_seconds = min(active_seconds, duration_minutes * 60)
    return active_seconds


def _period_key(period: str, today: date) -> str:
    if period == "daily":
        return today.isoformat()
    week_start = today - timedelta(days=today.weekday())
    return week_start.isoformat()


def refresh_gamification(user_id: str) -> dict[str, Any]:
    if not user_id:
        raise ValueError("An authenticated user is required for gamification.")
    state = _get_gamification_state(user_id)
    today = manila_today()

    tasks = get_tasks(user_id)
    sessions = list_study_sessions(user_id, limit=500)
    completed_tasks = [
        task for task in tasks
        if normalize_task_status(str(task.get("status", "pending"))) == "completed"
    ]
    on_time_tasks = [
        task for task in completed_tasks
        if task.get("due_date")
        and task.get("completed_on")
        and str(task["completed_on"])[:10] <= str(task["due_date"])[:10]
    ]
    eligible_sessions = [
        session for session in sessions
        if _active_session_seconds(session) >= MIN_XP_SESSION_MINUTES * 60
    ]
    eligible_study_dates = {
        manila_today(_parse_timestamp(session["ended_at"]))
        for session in eligible_sessions
        if session.get("ended_at")
    }
    most_recent_study_date = max(eligible_study_dates, default=None)
    if most_recent_study_date is None:
        last_study_date = state.get("last_study_date")
        if last_study_date:
            try:
                parsed_last_study_date = date.fromisoformat(last_study_date)
            except (TypeError, ValueError):
                state["last_study_date"] = None
                state["streak"] = 0
            else:
                if parsed_last_study_date < today - timedelta(days=1):
                    state["streak"] = 0
    elif most_recent_study_date < today - timedelta(days=1):
        state["streak"] = 0
        state["last_study_date"] = most_recent_study_date.isoformat()
    else:
        streak = 1
        cursor = most_recent_study_date
        while cursor - timedelta(days=1) in eligible_study_dates:
            streak += 1
            cursor -= timedelta(days=1)
        state["streak"] = streak
        state["last_study_date"] = most_recent_study_date.isoformat()

    achievement_conditions = {
        "ach_1": bool(eligible_sessions),
        "ach_2": len(completed_tasks) >= 5,
        "ach_3": any(_active_session_seconds(session) >= 30 * 60 for session in sessions),
        "ach_4": state["streak"] >= 5,
        "ach_5": len(on_time_tasks) >= 3,
    }
    stored_achievements = {
        item.get("id"): item
        for item in state["achievements"]
        if isinstance(item, dict) and item.get("id")
    }
    achievements = []
    for definition in ACHIEVEMENT_DEFINITIONS:
        stored = stored_achievements.get(definition["id"], {})
        unlocked = bool(stored.get("unlocked"))
        if not unlocked and achievement_conditions[definition["id"]]:
            _award_xp_event(
                user_id,
                "achievement",
                definition["id"],
                int(definition["xpReward"]),
            )
            unlocked = True
        achievements.append({**definition, "unlocked": unlocked})

    daily_key = _period_key("daily", today)
    weekly_key = _period_key("weekly", today)
    tasks_today = sum(
        str(task.get("completed_on") or "")[:10] == daily_key
        for task in completed_tasks
    )
    tasks_this_week = sum(
        weekly_key <= str(task.get("completed_on") or "")[:10] <= today.isoformat()
        for task in completed_tasks
    )
    study_minutes_today = sum(
        int(session.get("minutes") or 0)
        for session in sessions
        if session.get("ended_at")
        and manila_today(_parse_timestamp(session["ended_at"])) == today
    )
    quest_progress = {
        "q_1": tasks_today,
        "q_2": study_minutes_today,
        "q_3": tasks_this_week,
    }
    quests = []
    for definition in QUEST_DEFINITIONS:
        period_key = daily_key if definition["period"] == "daily" else weekly_key
        progress = min(int(definition["target"]), quest_progress[definition["id"]])
        completed = progress >= int(definition["target"])
        if completed:
            _award_xp_event(
                user_id,
                "quest",
                f"{definition['id']}:{period_key}",
                int(definition["xpReward"]),
            )
        quests.append({
            **definition,
            "period_key": period_key,
            "progress": progress,
            "completed": completed,
        })

    state["achievements"] = achievements
    state["quests"] = quests
    _save_gamification_state(user_id, state)
    return {
        "xp": _get_xp_total(user_id),
        "streak": state["streak"],
        "lastStudyDate": state["last_study_date"],
        "achievements": achievements,
        "quests": quests,
    }
def _subject_name(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("Subject name must be a string.")
    name = value.strip()
    if not name or len(name) > 60:
        raise ValueError("Subject name must contain 1 to 60 characters.")
    return name


def _list_subject_rows(user_id: str, include_archived: bool = True) -> list[dict[str, Any]]:
    if use_supabase():
        params: dict[str, str] = {
            "user_id": f"eq.{user_id}",
            "select": "id,user_id,name,archived_at,created_at",
            "order": "name.asc",
        }
        if not include_archived:
            params["archived_at"] = "is.null"
        return supabase_request("GET", "subjects", params=params)
    initialize_database()
    query = "SELECT id, user_id, name, archived_at, created_at FROM subjects WHERE user_id = ?"
    params: tuple[Any, ...] = (user_id,)
    if not include_archived:
        query += " AND archived_at IS NULL"
    with connect() as connection:
        rows = connection.execute(query + " ORDER BY name COLLATE NOCASE", params).fetchall()
    return [dict(row) for row in rows]


def _get_subject(subject_id: str, user_id: str) -> Optional[dict[str, Any]]:
    if use_supabase():
        rows = supabase_request(
            "GET",
            "subjects",
            params={
                "id": f"eq.{subject_id}",
                "user_id": f"eq.{user_id}",
                "select": "id,user_id,name,archived_at,created_at",
                "limit": "1",
            },
        )
        return rows[0] if rows else None
    initialize_database()
    with connect() as connection:
        row = connection.execute(
            "SELECT id, user_id, name, archived_at, created_at FROM subjects WHERE id = ? AND user_id = ?",
            (subject_id, user_id),
        ).fetchone()
    return dict(row) if row else None


def create_subject(user_id: str, name: str) -> dict[str, Any]:
    if not user_id or user_id == "local-user" and use_supabase():
        raise ValueError("Sign in before creating a subject.")
    normalized_name = _subject_name(name)
    existing_names = {
        subject["name"].strip().casefold()
        for subject in _list_subject_rows(user_id)
    }
    if normalized_name.casefold() in existing_names:
        raise ConflictError("A subject with that name already exists.")
    subject = {
        "id": str(uuid4()),
        "user_id": user_id,
        "name": normalized_name,
        "archived_at": None,
        "created_at": utc_now().isoformat(),
    }
    if use_supabase():
        try:
            return supabase_request("POST", "subjects", json=subject)[0]
        except ValueError as error:
            if "HTTP 409" in str(error):
                raise ConflictError("A subject with that name already exists.") from error
            raise
    initialize_database()
    try:
        with connect() as connection:
            connection.execute(
                "INSERT INTO subjects (id, user_id, name, archived_at, created_at) VALUES (?, ?, ?, NULL, ?)",
                (subject["id"], user_id, normalized_name, subject["created_at"]),
            )
    except sqlite3.IntegrityError as error:
        raise ConflictError("A subject with that name already exists.") from error
    return subject


def _ensure_subjects_imported(user_id: str) -> None:
    progress = get_study_progress(user_id) or {}
    if progress.get("_legacy_subjects_imported_v1"):
        return
    legacy_names = progress.get("subjects", [])
    names = legacy_names if isinstance(legacy_names, list) else []
    existing = {
        subject["name"].strip().casefold()
        for subject in _list_subject_rows(user_id)
    }
    for candidate in names:
        try:
            name = _subject_name(candidate)
        except ValueError:
            continue
        if name.casefold() in existing:
            continue
        try:
            create_subject(user_id, name)
        except ConflictError:
            pass
        existing.add(name.casefold())
    clean_progress = {
        key: value for key, value in progress.items()
        if key not in {"subjects", "subjectTime"}
    }
    clean_progress["_legacy_subjects_imported_v1"] = True
    if not use_supabase():
        with connect() as connection:
            connection.execute(
                """
                UPDATE tasks
                   SET subject_id = (
                       SELECT subjects.id FROM subjects
                        WHERE subjects.user_id = ?
                          AND lower(trim(subjects.name)) = lower(trim(tasks.subject))
                        LIMIT 1
                   )
                 WHERE subject_id IS NULL
                   AND (user_id = ? OR user_id IS NULL)
                """,
                (user_id, user_id),
            )
    save_study_progress(user_id, clean_progress, preserve_internal=True)


def list_subjects(user_id: str, include_archived: bool = False) -> list[dict[str, Any]]:
    if not user_id or user_id == "local-user" and use_supabase():
        return []
    _ensure_subjects_imported(user_id)
    return _list_subject_rows(user_id, include_archived=include_archived)


def rename_subject(user_id: str, subject_id: str, name: str) -> dict[str, Any]:
    if not user_id or user_id == "local-user" and use_supabase():
        raise ValueError("Sign in before renaming a subject.")
    subject = _get_subject(subject_id, user_id)
    if subject is None:
        raise NotFoundError("Subject not found.")
    if subject["archived_at"] is not None:
        raise ConflictError("Archived subjects cannot be renamed.")
    normalized_name = _subject_name(name)
    if any(
        existing["id"] != subject_id
        and existing["name"].strip().casefold() == normalized_name.casefold()
        for existing in _list_subject_rows(user_id)
    ):
        raise ConflictError("A subject with that name already exists.")
    if use_supabase():
        try:
            result = supabase_request(
                "PATCH",
                "subjects",
                params={"id": f"eq.{subject_id}", "user_id": f"eq.{user_id}"},
                json={"name": normalized_name},
            )
        except ValueError as error:
            if "HTTP 409" in str(error):
                raise ConflictError("A subject with that name already exists.") from error
            raise
        if not result:
            raise NotFoundError("Subject not found.")
        return result[0]
    try:
        with connect() as connection:
            connection.execute(
                "UPDATE subjects SET name = ? WHERE id = ? AND user_id = ?",
                (normalized_name, subject_id, user_id),
            )
    except sqlite3.IntegrityError as error:
        raise ConflictError("A subject with that name already exists.") from error
    return _get_subject(subject_id, user_id) or subject


def archive_subject(user_id: str, subject_id: str) -> dict[str, Any]:
    if not user_id or user_id == "local-user" and use_supabase():
        raise ValueError("Sign in before archiving a subject.")
    subject = _get_subject(subject_id, user_id)
    if subject is None:
        raise NotFoundError("Subject not found.")
    if subject["archived_at"] is not None:
        return subject
    archived_at = utc_now().isoformat()
    if use_supabase():
        result = supabase_request(
            "PATCH",
            "subjects",
            params={"id": f"eq.{subject_id}", "user_id": f"eq.{user_id}"},
            json={"archived_at": archived_at},
        )
        if not result:
            raise NotFoundError("Subject not found.")
        return result[0]
    with connect() as connection:
        connection.execute(
            "UPDATE subjects SET archived_at = ? WHERE id = ? AND user_id = ?",
            (archived_at, subject_id, user_id),
        )
    return _get_subject(subject_id, user_id) or subject


def _parse_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def study_session_remaining_seconds(
    session: dict[str, Any],
    now: Optional[datetime] = None,
) -> int:
    stopped_at = _parse_timestamp(session["paused_at"]) if session.get("paused_at") else (now or utc_now())
    elapsed = max(
        0,
        int((stopped_at - _parse_timestamp(session["started_at"])).total_seconds())
        - int(session.get("paused_seconds") or 0),
    )
    duration_seconds = int(session.get("duration_minutes") or 25) * 60
    return max(0, duration_seconds - min(elapsed, duration_seconds))


def _with_subject_name(session: dict[str, Any], subjects: list[dict[str, Any]]) -> dict[str, Any]:
    subject = next((item for item in subjects if item["id"] == session["subject_id"]), None)
    return {**session, "subject_name": subject["name"] if subject else "Archived subject"}


def start_study_session(
    user_id: str,
    subject_id: str,
    duration_minutes: int = 25,
    task_id: Optional[str] = None,
    source: str = "web",
    pomodoro: bool = False,
) -> dict[str, Any]:
    if not user_id or user_id == "local-user" and use_supabase():
        raise ValueError("Sign in before starting a study session.")
    if duration_minutes < 1 or duration_minutes > 240:
        raise ValueError("Session duration must be from 1 to 240 minutes.")
    if source not in {"web", "voice", "device"}:
        raise ValueError("Unsupported study session source.")
    subject = _get_subject(subject_id, user_id)
    if subject is None or subject["archived_at"] is not None:
        raise NotFoundError("Choose an active subject.")
    if task_id:
        owned_tasks = get_tasks(user_id)
        task = next((item for item in owned_tasks if item["id"] == task_id), None)
        if task is None:
            raise NotFoundError("Task not found.")
        if task.get("subject_id") and task["subject_id"] != subject_id:
            raise ValueError("The session subject must match the selected task's subject.")
    if get_open_study_session(user_id):
        raise ConflictError("You already have an open study session.")
    session = {
        "id": str(uuid4()),
        "user_id": user_id,
        "subject_id": subject_id,
        "task_id": task_id,
        "started_at": utc_now().isoformat(),
        "ended_at": None,
        "duration_minutes": duration_minutes,
        "paused_at": None,
        "paused_seconds": 0,
        "minutes": None,
        "pomodoro": bool(pomodoro),
        "source": source,
    }
    if use_supabase():
        try:
            result = supabase_request("POST", "study_sessions", json=session)
        except ValueError as error:
            if "HTTP 409" in str(error) or "one_open_session_per_user" in str(error):
                raise ConflictError("You already have an open study session.") from error
            raise
        return _with_subject_name(result[0], [subject])
    initialize_database()
    try:
        with connect() as connection:
            connection.execute(
                """
                INSERT INTO study_sessions
                    (id, user_id, subject_id, task_id, started_at, ended_at, duration_minutes,
                     paused_at, paused_seconds, minutes, pomodoro, source)
                VALUES (?, ?, ?, ?, ?, NULL, ?, NULL, 0, NULL, ?, ?)
                """,
                (
                    session["id"], user_id, subject_id, task_id, session["started_at"],
                    duration_minutes, int(bool(pomodoro)), source,
                ),
            )
    except sqlite3.IntegrityError as error:
        if "one_open_session_per_user" in str(error) or "UNIQUE constraint failed" in str(error):
            raise ConflictError("You already have an open study session.") from error
        raise
    return _with_subject_name(session, [subject])


def get_open_study_session(user_id: str) -> Optional[dict[str, Any]]:
    if not user_id or user_id == "local-user" and use_supabase():
        return None
    if use_supabase():
        sessions = supabase_request(
            "GET",
            "study_sessions",
            params={
                "user_id": f"eq.{user_id}",
                "ended_at": "is.null",
                "select": "*",
                "limit": "1",
            },
        )
    else:
        initialize_database()
        with connect() as connection:
            row = connection.execute(
                "SELECT * FROM study_sessions WHERE user_id = ? AND ended_at IS NULL LIMIT 1",
                (user_id,),
            ).fetchone()
        sessions = [dict(row)] if row else []
    return _with_subject_name(sessions[0], _list_subject_rows(user_id)) if sessions else None


def get_open_device_study_sessions() -> list[dict[str, Any]]:
    if use_supabase():
        sessions = supabase_request(
            "GET",
            "study_sessions",
            params={
                "source": "eq.device",
                "ended_at": "is.null",
                "select": "*",
                "order": "started_at.desc",
                "limit": "10",
            },
        )
    else:
        initialize_database()
        with connect() as connection:
            rows = connection.execute(
                "SELECT * FROM study_sessions WHERE source = 'device' AND ended_at IS NULL "
                "ORDER BY started_at DESC LIMIT 10"
            ).fetchall()
        sessions = [dict(row) for row in rows]
    return [
        _with_subject_name(session, _list_subject_rows(session["user_id"]))
        for session in sessions
    ]


def get_study_session(user_id: str, session_id: str) -> Optional[dict[str, Any]]:
    if use_supabase():
        sessions = supabase_request(
            "GET",
            "study_sessions",
            params={
                "id": f"eq.{session_id}",
                "user_id": f"eq.{user_id}",
                "select": "*",
                "limit": "1",
            },
        )
    else:
        initialize_database()
        with connect() as connection:
            row = connection.execute(
                "SELECT * FROM study_sessions WHERE id = ? AND user_id = ?",
                (session_id, user_id),
            ).fetchone()
        sessions = [dict(row)] if row else []
    return _with_subject_name(sessions[0], _list_subject_rows(user_id)) if sessions else None


def get_study_session_by_id(session_id: str) -> Optional[dict[str, Any]]:
    if use_supabase():
        sessions = supabase_request(
            "GET",
            "study_sessions",
            params={"id": f"eq.{session_id}", "select": "*", "limit": "1"},
        )
    else:
        initialize_database()
        with connect() as connection:
            row = connection.execute(
                "SELECT * FROM study_sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
        sessions = [dict(row)] if row else []
    if not sessions:
        return None
    session = sessions[0]
    return _with_subject_name(session, _list_subject_rows(session["user_id"]))


def list_study_sessions(user_id: str, limit: int = 100) -> list[dict[str, Any]]:
    if not user_id or user_id == "local-user" and use_supabase():
        return []
    if use_supabase():
        sessions = supabase_request(
            "GET",
            "study_sessions",
            params={
                "user_id": f"eq.{user_id}",
                "ended_at": "not.is.null",
                "select": "*",
                "order": "started_at.desc",
                "limit": str(max(1, min(limit, 500))),
            },
        )
    else:
        initialize_database()
        with connect() as connection:
            rows = connection.execute(
                "SELECT * FROM study_sessions WHERE user_id = ? AND ended_at IS NOT NULL "
                "ORDER BY started_at DESC LIMIT ?",
                (user_id, max(1, min(limit, 500))),
            ).fetchall()
        sessions = [dict(row) for row in rows]
    subjects = _list_subject_rows(user_id)
    return [_with_subject_name(session, subjects) for session in sessions]


def _update_session(
    user_id: str,
    session_id: str,
    fields: dict[str, Any],
    required_paused_at: Optional[str] = None,
    require_unpaused: bool = False,
    subject_name: Optional[str] = None,
) -> dict[str, Any]:
    params = {"id": f"eq.{session_id}", "user_id": f"eq.{user_id}", "ended_at": "is.null"}
    if required_paused_at is not None:
        params["paused_at"] = f"eq.{required_paused_at}"
    elif require_unpaused:
        params["paused_at"] = "is.null"
    if use_supabase():
        result = supabase_request("PATCH", "study_sessions", params=params, json=fields)
    else:
        assignments = ", ".join(f"{key} = ?" for key in fields)
        where = "id = ? AND user_id = ? AND ended_at IS NULL"
        values = list(fields.values()) + [session_id, user_id]
        if required_paused_at is not None:
            where += " AND paused_at = ?"
            values.append(required_paused_at)
        elif require_unpaused:
            where += " AND paused_at IS NULL"
        with connect() as connection:
            connection.execute(
                f"UPDATE study_sessions SET {assignments} WHERE {where}",
                values,
            )
        result = []
        updated = get_study_session(user_id, session_id)
        if updated and ("ended_at" in fields or updated["ended_at"] is None):
            result = [updated]
    if not result:
        raise ConflictError("Study session is no longer open or has changed.")
    if subject_name is not None:
        return {**result[0], "subject_name": subject_name}
    return _with_subject_name(result[0], _list_subject_rows(user_id))


def pause_study_session(user_id: str, session_id: str) -> dict[str, Any]:
    session = get_study_session(user_id, session_id)
    if session is None:
        raise NotFoundError("Study session not found.")
    if session["ended_at"] is not None:
        raise ConflictError("Study session is already complete.")
    if session.get("paused_at"):
        return session
    return _update_session(
        user_id,
        session_id,
        {"paused_at": utc_now().isoformat()},
        require_unpaused=True,
        subject_name=session.get("subject_name"),
    )


def resume_study_session(user_id: str, session_id: str) -> dict[str, Any]:
    session = get_study_session(user_id, session_id)
    if session is None:
        raise NotFoundError("Study session not found.")
    if session["ended_at"] is not None:
        raise ConflictError("Study session is already complete.")
    paused_at = session.get("paused_at")
    if not paused_at:
        return session
    now = utc_now()
    paused_seconds = int(session.get("paused_seconds") or 0) + max(
        0, int((now - _parse_timestamp(paused_at)).total_seconds())
    )
    return _update_session(
        user_id,
        session_id,
        {"paused_at": None, "paused_seconds": paused_seconds},
        required_paused_at=paused_at,
        subject_name=session.get("subject_name"),
    )


def stop_study_session(user_id: str, session_id: str) -> dict[str, Any]:
    session = get_study_session(user_id, session_id)
    if session is None:
        raise NotFoundError("Study session not found.")
    if session["ended_at"] is not None:
        return session
    now = utc_now()
    started_at = _parse_timestamp(session["started_at"])
    paused_seconds = int(session.get("paused_seconds") or 0)
    paused_at = session.get("paused_at")
    if paused_at:
        paused_seconds += max(0, int((now - _parse_timestamp(paused_at)).total_seconds()))
    active_seconds = max(0, int((now - started_at).total_seconds()) - paused_seconds)
    active_seconds = min(active_seconds, int(session["duration_minutes"]) * 60)
    minutes = (active_seconds + 59) // 60
    updated = _update_session(
        user_id,
        session_id,
        {
            "ended_at": now.isoformat(),
            "paused_at": None,
            "paused_seconds": paused_seconds,
            "minutes": minutes,
        },
        subject_name=session.get("subject_name"),
    )
    refresh_gamification(user_id)
    return updated


def cancel_study_session(user_id: str, session_id: str) -> None:
    if use_supabase():
        result = supabase_request(
            "DELETE",
            "study_sessions",
            params={
                "id": f"eq.{session_id}",
                "user_id": f"eq.{user_id}",
                "ended_at": "is.null",
            },
        )
        if not result:
            raise NotFoundError("Open study session not found.")
        return
    with connect() as connection:
        cursor = connection.execute(
            "DELETE FROM study_sessions WHERE id = ? AND user_id = ? AND ended_at IS NULL",
            (session_id, user_id),
        )
    if cursor.rowcount == 0:
        raise NotFoundError("Open study session not found.")


def save_voice_note(user_id: str, transcript: str) -> dict[str, Any]:
    transcript = re.sub(r"^[\s.,;:!?-]+", "", transcript).strip()
    if not transcript:
        raise ValueError("Voice note transcript cannot be empty.")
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


def update_voice_note(user_id: str, note_id: str, transcript: str) -> dict[str, Any] | None:
    transcript = transcript.strip()
    if not transcript:
        raise ValueError("Voice note transcript cannot be empty.")
    if use_supabase():
        if not user_id or user_id == "local-user":
            return None
        result = supabase_request(
            "PATCH",
            "voice_notes",
            params={
                "user_id": f"eq.{user_id}",
                "id": f"eq.{note_id}",
                "select": "id,transcript,created_at",
            },
            json={"transcript": transcript},
        )
        return result[0] if result else None

    initialize_database()
    with connect() as connection:
        cursor = connection.execute(
            "UPDATE voice_notes SET transcript = ? WHERE user_id = ? AND id = ?",
            (transcript, user_id, note_id),
        )
        if cursor.rowcount == 0:
            return None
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


def delete_memory_message(
    message_id: str,
    session_id: str,
    user_id: Optional[str] = None,
) -> bool:
    session = session_id or "default"
    if use_supabase():
        params = {
            "id": f"eq.{message_id}",
            "session_id": f"eq.{session}",
            "select": "id",
        }
        if user_id:
            params["user_id"] = f"eq.{user_id}"
        return bool(supabase_request("DELETE", "conversation_memory", params=params))

    initialize_database()
    with connect() as connection:
        cursor = connection.execute(
            "DELETE FROM conversation_memory WHERE id = ? AND session_id = ?" +
            (" AND user_id = ?" if user_id else ""),
            (message_id, session, user_id) if user_id else (message_id, session),
        )
    return cursor.rowcount > 0


def row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    result = dict(row)
    if result.get("user_id") is None:
        result.pop("user_id", None)
    return result


def _tool_schema(
    name: str,
    description: str,
    properties: dict[str, dict[str, Any]],
    required: list[str],
) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        },
    }


_NULLABLE_STRING = {"type": ["string", "null"]}
TOOL_SCHEMAS = [
    _tool_schema("create_task", "Create a task in an existing subject.", {
        "title": {"type": "string"},
        "subject": _NULLABLE_STRING,
        "due_date": _NULLABLE_STRING,
        "priority": {"type": ["string", "null"], "enum": ["low", "medium", "high", None]},
        "notes": _NULLABLE_STRING,
    }, ["title", "subject", "due_date", "priority", "notes"]),
    _tool_schema("get_tasks", "List tasks, defaulting to unfinished tasks only. Use status all only when the user explicitly asks for all tasks.", {
        "status": {"type": "string", "enum": ["active", "pending", "in_progress", "completed", "all"]},
    }, ["status"]),
    _tool_schema("search_tasks", "Search tasks by subject, title or notes text, exact due date, due-date range, overdue state, priority, or status. Sort by due_date, priority, created_at, or title; return at most 50.", {
        "subject": _NULLABLE_STRING,
        "due_date": _NULLABLE_STRING,
        "overdue": {"type": ["boolean", "null"]},
        "priority": {"type": ["string", "null"], "enum": ["low", "medium", "high", None]},
        "status": {"type": ["string", "null"], "enum": ["active", "pending", "in_progress", "completed", "all", None]},
        "query": _NULLABLE_STRING,
        "due_date_from": _NULLABLE_STRING,
        "due_date_to": _NULLABLE_STRING,
        "sort_by": {"type": "string", "enum": ["due_date", "priority", "created_at", "title"]},
        "sort_order": {"type": "string", "enum": ["asc", "desc"]},
        "limit": {"type": "integer"},
    }, ["subject", "due_date", "overdue", "priority", "status", "query", "due_date_from", "due_date_to", "sort_by", "sort_order", "limit"]),
    _tool_schema("get_top_priority_task", "Find the user's highest-priority incomplete task, using saved priority and due date.", {}, []),
    _tool_schema("get_user_overview", "Read the full profile only when the user explicitly asks for an overall profile or complete overview.", {}, []),
    _tool_schema("get_progress_summary", "Read only the specifically requested level, XP, streak, quests, or achievements. Do not use for general analytics.", {
        "scope": {"type": "string", "enum": ["level", "xp", "streak", "quests", "achievements"]},
    }, ["scope"]),
    _tool_schema("get_voice_notes", "Search saved voice notes by transcript text or local date range; sort by newest or oldest and limit the results.", {
        "query": _NULLABLE_STRING,
        "date_from": _NULLABLE_STRING,
        "date_to": _NULLABLE_STRING,
        "sort_order": {"type": "string", "enum": ["asc", "desc"]},
        "limit": {"type": "integer"},
    }, ["query", "date_from", "date_to", "sort_order", "limit"]),
    _tool_schema("save_voice_note", "Save the supplied text as a voice note only when explicitly requested.", {
        "transcript": {"type": "string"},
    }, ["transcript"]),
    _tool_schema("complete_task", "Complete one uniquely matched task.", {
        "task_id": {"type": "string"},
    }, ["task_id"]),
    _tool_schema("delete_task", "Request deletion of one uniquely matched task; always confirm with the user first.", {
        "task_id": {"type": "string"},
    }, ["task_id"]),
    _tool_schema("create_reminder", "Create a reminder. If only a time is given, schedule it for today; if no time is given, schedule it by date.", {
        "title": {"type": "string"},
        "remind_at": _NULLABLE_STRING,
    }, ["title", "remind_at"]),
    _tool_schema("get_schedule", "List upcoming reminders, excluding past and completed reminders.", {}, []),
    _tool_schema("search_reminders", "Find reminders by title, date range, or status. Defaults to upcoming reminders and can include completed, overdue, or all reminders when explicitly requested.", {
        "query": _NULLABLE_STRING,
        "date_from": _NULLABLE_STRING,
        "date_to": _NULLABLE_STRING,
        "status": {"type": ["string", "null"], "enum": ["upcoming", "pending", "completed", "overdue", "all", None]},
        "sort_by": {"type": "string", "enum": ["remind_at", "title", "created_at"]},
        "sort_order": {"type": "string", "enum": ["asc", "desc"]},
        "limit": {"type": "integer"},
    }, ["query", "date_from", "date_to", "status", "sort_by", "sort_order", "limit"]),
    _tool_schema("complete_reminder", "Mark one uniquely matched reminder as done.", {
        "reminder_id": {"type": "string"},
    }, ["reminder_id"]),
    _tool_schema("delete_reminder", "Request deletion of one uniquely matched reminder; always confirm with the user first.", {
        "reminder_id": {"type": "string"},
    }, ["reminder_id"]),
    _tool_schema(
        "start_study_session",
        "Start a study session for an existing subject. Honor explicitly requested minutes or hours. "
        "Duration presets are Rest & Review 10 minutes, Quick Burst 15 minutes, a regular 25-minute focus "
        "session, and Deep Work 90 minutes. Set pomodoro=true only when the user explicitly requests the "
        "Pomodoro technique, which includes breaks.",
        {
        "subject": {"type": "string"},
        "duration_minutes": {"type": ["integer", "null"]},
        "pomodoro": {"type": "boolean"},
        },
        ["subject", "duration_minutes"],
    ),
    _tool_schema(
        "pause_study_session",
        "Pause the authenticated user's open study session without ending or saving it. "
        "Never use stop_study_session to satisfy a pause request.",
        {},
        [],
    ),
    _tool_schema("resume_study_session", "Resume the authenticated user's paused study session.", {}, []),
    _tool_schema(
        "stop_study_session",
        "End and save the authenticated user's open study session. Use only when the user asks to stop or end it, "
        "never when they ask to pause. A session can be stopped at any time.",
        {},
        [],
    ),
    _tool_schema("get_study_stats", "Read only study-time analytics for the requested period, optionally filtered to one subject.", {
        "period": {"type": "string", "enum": ["today", "week", "all_time"]},
        "subject": _NULLABLE_STRING,
    }, ["period", "subject"]),
    _tool_schema("get_task_stats", "Read task counts for one period and optional subject; use search_tasks when individual tasks are requested.", {
        "period": {"type": "string", "enum": ["today", "week", "all_time"]},
        "subject": _NULLABLE_STRING,
        "status": {"type": ["string", "null"], "enum": ["pending", "in_progress", "completed", None]},
        "overdue_only": {"type": "boolean"},
    }, ["period", "subject", "status", "overdue_only"]),
    _tool_schema("get_due_soon", "List incomplete tasks due in the requested number of days.", {
        "days": {"type": "integer"},
    }, ["days"]),
    _tool_schema("list_subjects", "List the user's active subjects.", {}, []),
]
TOOL_VALUE_LIMITS = {
    ("create_task", "title"): (1, 500),
    ("create_reminder", "title"): (1, 500),
    ("complete_task", "task_id"): (1, 500),
    ("delete_task", "task_id"): (1, 500),
    ("save_voice_note", "transcript"): (1, 20000),
    ("complete_reminder", "reminder_id"): (1, 500),
    ("delete_reminder", "reminder_id"): (1, 500),
    ("search_tasks", "limit"): (1, 50),
    ("search_reminders", "limit"): (1, 50),
    ("get_voice_notes", "limit"): (1, 50),
    ("start_study_session", "duration_minutes"): (1, 240),
    ("get_due_soon", "days"): (0, 30),
}

TOOL_DEFINITIONS = [
    {"name": schema["name"], "description": schema["description"]}
    for schema in TOOL_SCHEMAS
]

OPENAI_TOOL_DEFINITIONS = [
    {"type": "function", "function": {**schema, "strict": True}}
    for schema in TOOL_SCHEMAS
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
_TIME_VALUE_PATTERN = (
    r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2})(?::(?P<second>\d{2}))?)?"
    r"(?:\s*(?P<period>a\.?m\.?|p\.?m\.?))?"
)
_TIME_ONLY = re.compile(rf"^{_TIME_VALUE_PATTERN}$", re.IGNORECASE)
_TIME_PHRASE = re.compile(
    rf"(?<!\w)(?:(?P<connector>at|around|by|this)\s+)?"
    rf"(?P<time>{_TIME_VALUE_PATTERN})(?!\w)",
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
    """Resolve a spoken calendar date to an ISO date in Asia/Manila."""
    reference = today or manila_today()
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


def _parse_reminder_time(value: str) -> Optional[str]:
    match = _TIME_ONLY.fullmatch(value.strip())
    if match is None:
        return None

    hour = int(match.group("hour"))
    minute = int(match.group("minute") or 0)
    second = int(match.group("second") or 0)
    period = (match.group("period") or "").casefold().replace(".", "")
    if minute > 59 or second > 59:
        return None
    if period:
        if not 1 <= hour <= 12:
            return None
        hour %= 12
        if period.startswith("p"):
            hour += 12
    elif hour > 23:
        return None
    return f"{hour:02d}:{minute:02d}:{second:02d}"


def extract_reminder_time(text: str) -> tuple[str, Optional[str]]:
    for match in _TIME_PHRASE.finditer(text):
        time_text = match.group("time")
        connector = (match.group("connector") or "").casefold()
        if not connector and not match.group("period"):
            continue
        if connector == "this" and ":" not in time_text and not match.group("period"):
            continue

        reminder_time = _parse_reminder_time(time_text)
        if reminder_time is None:
            continue
        title = f"{text[:match.start()]} {text[match.end():]}".strip(" .,;:!?")
        title = re.sub(r"\s+", " ", title)
        return title, reminder_time
    return text.strip(" .,;:!?"), None


def _normalize_date_value(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Date values must be strings")
    resolved = resolve_calendar_date(value)
    if resolved:
        return resolved
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=MANILA)
    return parsed.astimezone(timezone.utc).isoformat()


def format_calendar_date(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    try:
        return date.fromisoformat(value).strftime("%B %d, %Y").replace(" 0", " ")
    except ValueError:
        return value


def format_calendar_datetime(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    try:
        if len(value) == 10:
            local_date = date.fromisoformat(value)
            local_time = None
        else:
            local_time = _parse_timestamp(value).astimezone(MANILA)
            local_date = local_time.date()
    except (TypeError, ValueError):
        return None

    today = manila_today()
    if local_date == today:
        day_label = "today"
    elif local_date == today + timedelta(days=1):
        day_label = "tomorrow"
    elif local_date == today - timedelta(days=1):
        day_label = "yesterday"
    else:
        day_label = local_date.strftime("%B %d").replace(" 0", " ")
    if local_time is None:
        return day_label
    time_label = local_time.strftime("%I:%M %p").lstrip("0")
    return f"{day_label} at {time_label}"


def _calendar_date_filter(value: Optional[str], field_name: str) -> Optional[date]:
    if value is None:
        return None
    resolved = resolve_calendar_date(value)
    if resolved:
        return date.fromisoformat(resolved)
    try:
        return date.fromisoformat(value[:10])
    except (TypeError, ValueError) as error:
        raise ValueError(f"{field_name} must be a valid calendar date.") from error


def _clean_item_title(title: str) -> str:
    title = re.sub(r"^about\s+my\s+", "", title.strip(), flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", title).strip(" .,;:!?")


def create_task(
    title: str,
    due_date: Optional[str] = None,
    priority: str = "medium",
    subject: str = "General",
    subject_id: Optional[str] = None,
    notes: str = "",
    status: str = "pending",
    user_id: Optional[str] = None,
) -> dict[str, Any]:
    title, extracted_date = extract_calendar_date(title)
    title = _clean_item_title(title)
    if title:
        title = title[0].upper() + title[1:]
    normalized_status = normalize_task_status(status)
    created_at = utc_now().isoformat()
    normalized_subject = _subject_name(subject or "General")
    task_user_id = user_id if user_id and user_id != "local-user" else None
    subject_owner_id = task_user_id or "local-user"
    if subject_id:
        if use_supabase() and not task_user_id:
            raise ValueError("Sign in before assigning a subject to a task.")
        linked_subject = _get_subject(subject_id, task_user_id or subject_owner_id)
        if linked_subject is None or linked_subject["archived_at"] is not None:
            raise NotFoundError("Choose an active subject.")
        normalized_subject = linked_subject["name"]
    else:
        if use_supabase():
            subject_id = None
        else:
            existing_subject = next(
                (
                    item for item in _list_subject_rows(subject_owner_id)
                    if item["name"].casefold() == normalized_subject.casefold()
                    and item["archived_at"] is None
                ),
                None,
            )
            if existing_subject:
                subject_id = existing_subject["id"]
            else:
                subject_id = create_subject(subject_owner_id, normalized_subject)["id"]
    if not isinstance(notes, str):
        raise ValueError("Task notes must be a string.")
    task = {
        "id": str(uuid4()),
        "title": title,
        "subject": normalized_subject,
        "subject_id": subject_id,
        "notes": notes,
        "due_date": _normalize_date_value(due_date) if due_date is not None else extracted_date,
        "priority": normalize_task_priority(priority),
        "status": normalized_status,
        "created_at": created_at,
        "completed_on": manila_today().isoformat() if normalized_status == "completed" else None,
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

            legacy_task = {
                key: value for key, value in task.items()
                if key not in {"subject", "subject_id", "notes"}
            }
            result = supabase_request("POST", "tasks", json=legacy_task)
            if result:
                result[0].setdefault("subject", "General")
                result[0].setdefault("subject_id", None)
                result[0].setdefault("notes", "")
                return result[0]
            legacy_task["subject"] = "General"
            legacy_task["subject_id"] = None
            legacy_task["notes"] = ""
            return legacy_task
        return result[0]
    initialize_database()
    with connect() as connection:
        connection.execute(
            "INSERT INTO tasks (id, user_id, title, subject, subject_id, notes, due_date, priority, status, created_at, completed_on) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                task["id"],
                task.get("user_id"),
                task["title"],
                task["subject"],
                task["subject_id"],
                task["notes"],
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
        subject_names = {
            subject["id"]: subject["name"]
            for subject in _list_subject_rows(user_id, include_archived=True)
        } if user_id else {}
        for task in tasks:
            task["priority"] = normalize_task_priority(task.get("priority"))
            task.setdefault("notes", "")
            if task.get("subject_id") in subject_names:
                task["subject"] = subject_names[task["subject_id"]]
            task.setdefault("subject", "General")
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
    tasks = [
        {**row_to_dict(row), "priority": normalize_task_priority(row["priority"])}
        for row in rows
    ]
    subject_names = {
        subject["id"]: subject["name"]
        for subject in _list_subject_rows(user_id or "local-user", include_archived=True)
    }
    for task in tasks:
        task.setdefault("notes", "")
        if task.get("subject_id") in subject_names:
            task["subject"] = subject_names[task["subject_id"]]
        task.setdefault("subject", "General")
    return tasks


def list_tasks_tool(
    user_id: Optional[str] = None,
    status: str = "active",
) -> list[dict[str, Any]]:
    if user_id is None and use_supabase():
        raise ValueError("Sign in to access your saved tasks.")
    if status not in {"active", "pending", "in_progress", "completed", "all"}:
        raise ValueError("Task list status must be active, pending, in_progress, completed, or all.")
    today = manila_today()
    priority_rank = {"high": 0, "medium": 1, "low": 2}
    tasks = []
    for task in get_tasks(user_id):
        task_status = normalize_task_status(str(task.get("status", "pending")))
        if status == "active" and task_status == "completed":
            continue
        if status in {"pending", "in_progress", "completed"} and task_status != status:
            continue
        tasks.append(task)

    def sort_key(task: dict[str, Any]) -> tuple[int, str, int, str]:
        task_status = normalize_task_status(str(task.get("status", "pending")))
        due_date = str(task.get("due_date") or "")[:10]
        try:
            parsed_due_date = date.fromisoformat(due_date)
        except ValueError:
            parsed_due_date = date.max
        overdue_rank = (
            0
            if task_status != "completed" and parsed_due_date < today
            else 1
        )
        return (
            overdue_rank,
            parsed_due_date.isoformat(),
            priority_rank[normalize_task_priority(task.get("priority"))],
            str(task.get("title") or "").casefold(),
        )

    tasks.sort(key=sort_key)
    return tasks


def get_top_priority_task(user_id: Optional[str] = None) -> Optional[dict[str, Any]]:
    if user_id is None and use_supabase():
        raise ValueError("Sign in to access your saved tasks.")

    active_tasks = [
        task for task in get_tasks(user_id)
        if normalize_task_status(str(task.get("status", "pending"))) != "completed"
    ]
    if not active_tasks:
        return None

    priority_rank = {"high": 0, "medium": 1, "low": 2}

    def task_rank(task: dict[str, Any]) -> tuple[int, str, int, str, str]:
        due_date = str(task.get("due_date") or "")[:10]
        try:
            due_date = date.fromisoformat(due_date).isoformat()
        except ValueError:
            due_date = "9999-12-31"
        status = normalize_task_status(str(task.get("status", "pending")))
        return (
            priority_rank[normalize_task_priority(task.get("priority"))],
            due_date or "9999-12-31",
            0 if status == "in_progress" else 1,
            str(task.get("created_at") or ""),
            str(task.get("title") or "").casefold(),
        )

    return min(active_tasks, key=task_rank)


def search_tasks(
    user_id: Optional[str] = None,
    subject: Optional[str] = None,
    due_date: Optional[str] = None,
    overdue: Optional[bool] = None,
    priority: Optional[str] = None,
    status: Optional[str] = None,
    query: Optional[str] = None,
    due_date_from: Optional[str] = None,
    due_date_to: Optional[str] = None,
    sort_by: str = "due_date",
    sort_order: str = "asc",
    limit: int = 20,
) -> list[dict[str, Any]]:
    if user_id is None and use_supabase():
        raise ValueError("Sign in to search your saved tasks.")

    target_date = None
    if due_date:
        target_date = resolve_calendar_date(due_date)
        if target_date is None:
            raise ValueError("Use a valid task date, such as 2026-12-30.")
    first_date = _calendar_date_filter(due_date_from, "Start date")
    last_date = _calendar_date_filter(due_date_to, "End date")
    if first_date and last_date and first_date > last_date:
        raise ValueError("Start date must be on or before end date.")
    normalized_priority = None
    if priority:
        normalized_priority = priority.strip().casefold()
        if normalized_priority not in TASK_PRIORITIES:
            raise ValueError("Task priority must be low, medium, or high.")
    normalized_status = None
    if status:
        normalized_status = status.strip().casefold()
        if normalized_status not in {"active", "all"}:
            normalized_status = normalize_task_status(normalized_status)
    subject_name = subject.strip().casefold() if subject else None
    text_query = query.strip().casefold() if query else None
    if sort_by not in {"due_date", "priority", "created_at", "title"}:
        raise ValueError("Task sort field must be due_date, priority, created_at, or title.")
    if sort_order not in {"asc", "desc"}:
        raise ValueError("Task sort order must be asc or desc.")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 50:
        raise ValueError("Task result limit must be between 1 and 50.")
    today = manila_today()

    matches = []
    for task in get_tasks(user_id):
        task_status = normalize_task_status(str(task.get("status", "pending")))
        if subject_name and subject_name not in str(task.get("subject") or "").strip().casefold():
            continue
        task_due_value = str(task.get("due_date") or "")[:10]
        if target_date and task_due_value != target_date:
            continue
        if first_date or last_date:
            try:
                task_due_date = date.fromisoformat(task_due_value)
            except ValueError:
                continue
            if first_date and task_due_date < first_date:
                continue
            if last_date and task_due_date > last_date:
                continue
        if normalized_priority and normalize_task_priority(task.get("priority")) != normalized_priority:
            continue
        if normalized_status in {None, "active"} and task_status == "completed":
            continue
        if normalized_status not in {None, "active", "all"} and task_status != normalized_status:
            continue
        if text_query and text_query not in (
            f"{task.get('title', '')} {task.get('notes', '')}".casefold()
        ):
            continue
        if overdue:
            try:
                task_due_date = date.fromisoformat(task_due_value)
            except ValueError:
                continue
            if task_due_date >= today or task_status == "completed":
                continue
        matches.append(task)

    priority_rank = {"high": 0, "medium": 1, "low": 2}

    def sort_key(task: dict[str, Any]) -> tuple[Any, ...]:
        if sort_by == "priority":
            value = priority_rank[normalize_task_priority(task.get("priority"))]
        elif sort_by == "created_at":
            value = str(task.get("created_at") or "")
        elif sort_by == "title":
            value = str(task.get("title") or "").casefold()
        else:
            value = str(task.get("due_date") or "9999-12-31")[:10]
        return value, str(task.get("title") or "").casefold()

    matches.sort(key=sort_key, reverse=sort_order == "desc")
    return matches[:limit]


def list_upcoming_reminders(user_id: Optional[str] = None) -> list[dict[str, Any]]:
    return search_reminders(user_id=user_id, status="pending", limit=50)


def get_user_overview(user_id: Optional[str] = None) -> dict[str, Any]:
    if user_id is None:
        if use_supabase():
            raise ValueError("Sign in to access your saved progress.")
        user_id = "local-user"

    progress = refresh_gamification(user_id)
    tasks = get_tasks(user_id)
    active_tasks = [
        task for task in tasks
        if normalize_task_status(str(task.get("status", "pending"))) != "completed"
    ]
    reminders = get_schedule(user_id)
    subjects = list_subjects(user_id)
    xp = int(progress.get("xp") or 0)
    return {
        "level": xp // 250 + 1,
        "xp": xp,
        "xp_in_level": xp % 250,
        "xp_to_next_level": 250 - xp % 250,
        "streak": int(progress.get("streak") or 0),
        "last_study_date": progress.get("lastStudyDate"),
        "study_stats": {
            period: get_study_stats(user_id, period)
            for period in ("today", "week", "all_time")
        },
        "subjects": [subject["name"] for subject in subjects],
        "tasks": {
            "active_count": len(active_tasks),
            "completed_count": len(tasks) - len(active_tasks),
            "top_priority": get_top_priority_task(user_id),
        },
        "pending_reminder_count": sum(
            str(reminder.get("status", "pending")).casefold() not in {"completed", "done"}
            for reminder in reminders
        ),
        "open_study_session": get_open_study_session(user_id),
        "unlocked_achievements": [
            achievement["name"]
            for achievement in progress.get("achievements", [])
            if achievement.get("unlocked")
        ],
        "quests": progress.get("quests", []),
    }


def complete_task(task_id: str, user_id: Optional[str] = None) -> dict[str, Any]:
    return update_task(task_id, {"status": "completed"}, user_id)


def update_task(task_id: str, fields: dict[str, Any], user_id: Optional[str] = None) -> dict[str, Any]:
    task_id = _resolve_task_id(task_id, user_id)
    allowed = {
        key: value for key, value in fields.items()
        if key in {"title", "subject", "subject_id", "notes", "due_date", "priority", "status"}
    }
    if "notes" in allowed and not isinstance(allowed["notes"], str):
        raise ValueError("Task notes must be a string.")
    if "subject_id" in allowed and allowed["subject_id"]:
        owner_id = user_id if user_id and user_id != "local-user" else "local-user"
        if use_supabase() and owner_id == "local-user":
            raise ValueError("Sign in before assigning a subject to a task.")
        linked_subject = _get_subject(str(allowed["subject_id"]), owner_id)
        current_task = next(
            (task for task in get_tasks(user_id) if task["id"] == task_id),
            None,
        )
        archived_assignment_is_unchanged = (
            linked_subject is not None
            and linked_subject["archived_at"] is not None
            and current_task is not None
            and current_task.get("subject_id") == linked_subject["id"]
        )
        if linked_subject is None or (
            linked_subject["archived_at"] is not None
            and not archived_assignment_is_unchanged
        ):
            raise NotFoundError("Choose an active subject.")
        allowed["subject_id"] = linked_subject["id"]
        allowed["subject"] = linked_subject["name"]
    elif "subject" in allowed:
        normalized_subject = _subject_name(allowed["subject"] or "General")
        allowed["subject"] = normalized_subject
        if not use_supabase():
            owner_id = user_id if user_id and user_id != "local-user" else "local-user"
            existing_subject = next(
                (
                    item for item in _list_subject_rows(owner_id)
                    if item["name"].casefold() == normalized_subject.casefold()
                    and item["archived_at"] is None
                ),
                None,
            )
            subject = existing_subject or create_subject(owner_id, normalized_subject)
            allowed["subject_id"] = subject["id"]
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
                allowed["completed_on"] = manila_today().isoformat()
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
                allowed["completed_on"] = manila_today().isoformat()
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
    task_id = _resolve_task_id(task_id, user_id)
    if use_supabase():
        params = {"id": f"eq.{task_id}"}
        if user_id: params["user_id"] = f"eq.{user_id}"
        supabase_request("DELETE", "tasks", params=params)
        return
    initialize_database()
    with connect() as connection:
        connection.execute("UPDATE study_sessions SET task_id = NULL WHERE task_id = ?", (task_id,))
        connection.execute("DELETE FROM tasks WHERE id = ?" + (" AND user_id = ?" if user_id else ""), (task_id, user_id) if user_id else (task_id,))


def save_voice_note_tool(user_id: Optional[str] = None, transcript: str = "") -> dict[str, Any]:
    if user_id is None and use_supabase():
        raise ValueError("Sign in to save voice notes.")
    return save_voice_note(user_id or "local-user", transcript)


def list_voice_notes_tool(
    user_id: Optional[str] = None,
    query: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    sort_order: str = "desc",
    limit: int = 5,
) -> list[dict[str, Any]]:
    if user_id is None and use_supabase():
        raise ValueError("Sign in to access your saved voice notes.")
    if sort_order not in {"asc", "desc"}:
        raise ValueError("Voice notes sort order must be asc or desc.")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 50:
        raise ValueError("Voice note result limit must be between 1 and 50.")
    first_date = _calendar_date_filter(date_from, "Start date")
    last_date = _calendar_date_filter(date_to, "End date")
    if first_date and last_date and first_date > last_date:
        raise ValueError("Start date must be on or before end date.")

    text_query = query.strip().casefold() if query else None
    notes = []
    for note in get_voice_notes(user_id or "local-user"):
        transcript = str(note.get("transcript") or "")
        if text_query and text_query not in transcript.casefold():
            continue
        try:
            note_date = manila_today(_parse_timestamp(str(note["created_at"])))
        except (KeyError, TypeError, ValueError):
            continue
        if first_date and note_date < first_date:
            continue
        if last_date and note_date > last_date:
            continue
        notes.append(note)
    notes.sort(key=lambda note: str(note.get("created_at") or ""), reverse=sort_order == "desc")
    return notes[:limit]



def create_reminder(title: str, remind_at: Optional[str] = None, user_id: Optional[str] = None) -> dict[str, Any]:
    title, extracted_date = extract_calendar_date(title)
    title, extracted_time = extract_reminder_time(title)
    title = _clean_item_title(title)
    supplied_date = None
    supplied_time = _parse_reminder_time(remind_at) if isinstance(remind_at, str) else None
    supplied_value = remind_at
    if supplied_time is not None:
        supplied_value = None
    elif remind_at is not None:
        date_time_text, supplied_date = extract_calendar_date(str(remind_at))
        date_time_text, supplied_time = extract_reminder_time(date_time_text)
        if supplied_date or supplied_time:
            supplied_value = None

    reminder_date = supplied_date or extracted_date
    reminder_time = supplied_time or extracted_time
    if supplied_value is not None:
        normalized_remind_at = _normalize_date_value(supplied_value)
        if (
            normalized_remind_at
            and re.fullmatch(r"\d{4}-\d{2}-\d{2}", normalized_remind_at)
            and reminder_time
        ):
            normalized_remind_at = _normalize_date_value(
                f"{normalized_remind_at}T{reminder_time}"
            )
    elif reminder_time:
        reminder_date = reminder_date or manila_today().isoformat()
        normalized_remind_at = _normalize_date_value(f"{reminder_date}T{reminder_time}")
    else:
        normalized_remind_at = reminder_date

    reminder = {
        "id": str(uuid4()),
        "title": title,
        "remind_at": normalized_remind_at,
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


def update_reminder(
    reminder_id: str,
    title: str,
    remind_at: Optional[str],
    user_id: Optional[str] = None,
) -> dict[str, Any]:
    title = _clean_item_title(title)
    if not title:
        raise ValueError("Reminder title cannot be empty.")
    normalized_remind_at = _normalize_date_value(remind_at) if remind_at is not None else None
    if use_supabase():
        result = supabase_request(
            "PATCH",
            "reminders",
            params={
                "id": f"eq.{reminder_id}",
                **({"user_id": f"eq.{user_id}"} if user_id else {}),
            },
            json={"title": title, "remind_at": normalized_remind_at},
        )
        if result:
            return result[0]
        raise ValueError(f"Reminder not found: {reminder_id}")

    initialize_database()
    with connect() as connection:
        condition = "id = ?" + (" AND user_id = ?" if user_id else "")
        values = (title, normalized_remind_at, reminder_id, user_id) if user_id else (
            title, normalized_remind_at, reminder_id
        )
        connection.execute(
            "UPDATE reminders SET title = ?, remind_at = ? WHERE " + condition,
            values,
        )
        row = connection.execute(
            "SELECT * FROM reminders WHERE " + condition,
            (reminder_id, user_id) if user_id else (reminder_id,),
        ).fetchone()
    if row is None:
        raise ValueError(f"Reminder not found: {reminder_id}")
    return row_to_dict(row)


def delete_reminder(reminder_id: str, user_id: Optional[str] = None) -> dict[str, Any]:
    reminder = next(
        (item for item in get_schedule(user_id) if str(item.get("id")) == reminder_id),
        None,
    )
    if use_supabase():
        result = supabase_request(
            "DELETE",
            "reminders",
            params={"id": f"eq.{reminder_id}", "select": "id", **({"user_id": f"eq.{user_id}"} if user_id else {})},
        )
        if not result:
            raise ValueError(f"Reminder not found: {reminder_id}")
        return reminder or {"id": reminder_id}

    initialize_database()
    with connect() as connection:
        condition = "id = ?" + (" AND user_id = ?" if user_id else "")
        values = (reminder_id, user_id) if user_id else (reminder_id,)
        cursor = connection.execute("DELETE FROM reminders WHERE " + condition, values)
        if cursor.rowcount == 0:
            raise ValueError(f"Reminder not found: {reminder_id}")
    return reminder or {"id": reminder_id}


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


def search_reminders(
    user_id: Optional[str] = None,
    query: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    status: Optional[str] = "pending",
    sort_by: str = "remind_at",
    sort_order: str = "asc",
    limit: int = 10,
) -> list[dict[str, Any]]:
    if user_id is None and use_supabase():
        raise ValueError("Sign in to search your saved reminders.")
    first_date = _calendar_date_filter(date_from, "Start date")
    last_date = _calendar_date_filter(date_to, "End date")
    if first_date and last_date and first_date > last_date:
        raise ValueError("Start date must be on or before end date.")
    normalized_status = status.strip().casefold() if status else None
    if normalized_status not in {None, "all", "upcoming", "pending", "completed", "overdue"}:
        raise ValueError("Reminder status must be upcoming, pending, completed, overdue, or all.")
    if sort_by not in {"remind_at", "title", "created_at"}:
        raise ValueError("Reminder sort field must be remind_at, title, or created_at.")
    if sort_order not in {"asc", "desc"}:
        raise ValueError("Reminder sort order must be asc or desc.")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 50:
        raise ValueError("Reminder result limit must be between 1 and 50.")

    text_query = query.strip().casefold() if query else None
    today = manila_today()
    matches = []
    for reminder in get_schedule(user_id):
        reminder_status = str(reminder.get("status", "pending")).casefold()
        if reminder_status == "done":
            reminder_status = "completed"
        reminder_date = None
        reminder_at = reminder.get("remind_at")
        if reminder_at:
            try:
                reminder_date = _calendar_date_filter(str(reminder_at), "Reminder date")
                if "T" in str(reminder_at) or " " in str(reminder_at):
                    reminder_date = manila_today(_parse_timestamp(str(reminder_at)))
            except (TypeError, ValueError):
                reminder_date = None
        if normalized_status in {"upcoming", "pending"} and reminder_status == "completed":
            continue
        if normalized_status == "completed" and reminder_status != "completed":
            continue
        if normalized_status == "overdue":
            if reminder_status == "completed" or reminder_date is None or reminder_date >= today:
                continue
        if normalized_status in {"upcoming", "pending"}:
            if reminder_status == "completed" or reminder_date is None or reminder_date < today:
                continue
        if text_query and text_query not in str(reminder.get("title") or "").casefold():
            continue
        if first_date and (reminder_date is None or reminder_date < first_date):
            continue
        if last_date and (reminder_date is None or reminder_date > last_date):
            continue
        matches.append(reminder)

    def sort_key(reminder: dict[str, Any]) -> tuple[bool, str, str]:
        value = reminder.get(sort_by)
        if sort_by == "title":
            normalized_value = str(value or "").casefold()
        else:
            normalized_value = str(value or "")
        return value is None, normalized_value, str(reminder.get("title") or "").casefold()

    matches.sort(key=sort_key, reverse=sort_order == "desc")
    return matches[:limit]


def get_task_stats(
    user_id: str,
    period: str = "all_time",
    subject: Optional[str] = None,
    status: Optional[str] = None,
    overdue_only: bool = False,
) -> dict[str, Any]:
    if period not in {"today", "week", "all_time"}:
        raise ValueError("Task statistics period must be today, week, or all_time.")
    normalized_status = normalize_task_status(status) if status else None
    today = manila_today()
    period_start = today
    if period == "week":
        period_start = today - timedelta(days=today.weekday())
    subject_name = subject.strip().casefold() if subject else None
    tasks = []
    for task in get_tasks(user_id):
        if subject_name and subject_name not in str(task.get("subject") or "").casefold():
            continue
        task_status = normalize_task_status(str(task.get("status", "pending")))
        if normalized_status and task_status != normalized_status:
            continue
        if overdue_only:
            try:
                task_due_date = date.fromisoformat(str(task.get("due_date") or "")[:10])
            except ValueError:
                continue
            if task_due_date >= today or task_status == "completed":
                continue
        if period != "all_time":
            try:
                created_date = manila_today(_parse_timestamp(str(task["created_at"])))
            except (KeyError, TypeError, ValueError):
                continue
            if not period_start <= created_date <= today:
                continue
        tasks.append(task)

    completed = [
        task for task in tasks
        if normalize_task_status(str(task.get("status", "pending"))) == "completed"
    ]
    active = [task for task in tasks if task not in completed]
    overdue = 0
    for task in active:
        try:
            if date.fromisoformat(str(task.get("due_date") or "")[:10]) < today:
                overdue += 1
        except ValueError:
            continue
    return {
        "period": period,
        "subject": subject,
        "total": len(tasks),
        "completed": len(completed),
        "active": len(active),
        "overdue": overdue,
    }


def get_progress_summary(user_id: str, scope: str) -> dict[str, Any]:
    if scope not in {"level", "xp", "streak", "quests", "achievements"}:
        raise ValueError("Progress scope must be level, xp, streak, quests, or achievements.")
    progress = refresh_gamification(user_id)
    xp = int(progress.get("xp") or 0)
    if scope == "level":
        return {"scope": scope, "level": xp // 250 + 1}
    if scope == "xp":
        return {"scope": scope, "xp": xp, "xp_to_next_level": 250 - xp % 250}
    if scope == "streak":
        return {"scope": scope, "streak": int(progress.get("streak") or 0)}
    if scope == "quests":
        return {
            "scope": scope,
            "quests": [
                {
                    "title": quest.get("title", "Quest"),
                    "progress": quest.get("progress", 0),
                    "target": quest.get("target", 0),
                }
                for quest in progress.get("quests", [])
            ],
        }
    return {
        "scope": scope,
        "achievements": [
            achievement["name"]
            for achievement in progress.get("achievements", [])
            if achievement.get("unlocked")
        ],
    }


def get_study_stats(
    user_id: str,
    period: str = "week",
    subject: Optional[str] = None,
) -> dict[str, Any]:
    if period not in {"today", "week", "all_time"}:
        raise ValueError("Study statistics period must be today, week, or all_time.")
    today = manila_today()
    period_start = today
    if period == "week":
        period_start = today - timedelta(days=today.weekday())

    sessions = list_study_sessions(user_id, limit=500)
    if period != "all_time":
        sessions = [
            session for session in sessions
            if session.get("ended_at")
            and period_start <= manila_today(_parse_timestamp(session["ended_at"])) <= today
        ]
    if subject:
        subject_query = subject.strip().casefold()
        sessions = [
            session for session in sessions
            if subject_query in str(session.get("subject_name") or "").casefold()
        ]
    subject_minutes: dict[str, int] = {}
    for session in sessions:
        subject_name = str(session.get("subject_name") or "Study")
        subject_minutes[subject_name] = subject_minutes.get(subject_name, 0) + int(session.get("minutes") or 0)
    return {
        "period": period,
        "start_date": None if period == "all_time" else period_start.isoformat(),
        "end_date": None if period == "all_time" else today.isoformat(),
        "session_count": len(sessions),
        "total_minutes": sum(subject_minutes.values()),
        "by_subject": [
            {"subject": name, "minutes": minutes}
            for name, minutes in sorted(subject_minutes.items(), key=lambda item: (-item[1], item[0].casefold()))
        ],
        "subject": subject,
    }


def get_due_soon(user_id: str, days: int = 7) -> dict[str, Any]:
    if not isinstance(days, int) or isinstance(days, bool) or not 0 <= days <= 30:
        raise ValueError("Due-soon window must be between 0 and 30 days.")
    today = manila_today()
    last_day = today + timedelta(days=days)
    due_tasks = []
    for task in get_tasks(user_id):
        if normalize_task_status(str(task.get("status", "pending"))) == "completed":
            continue
        due_date = task.get("due_date")
        if not isinstance(due_date, str) or not due_date:
            continue
        try:
            due_day = date.fromisoformat(due_date[:10])
        except ValueError:
            continue
        if today <= due_day <= last_day:
            due_tasks.append(task)
    return {"start_date": today.isoformat(), "end_date": last_day.isoformat(), "tasks": due_tasks}


def start_study_session_tool(
    user_id: str,
    subject: str,
    duration_minutes: Optional[int] = None,
    pomodoro: bool = False,
    source: str = "web",
) -> dict[str, Any]:
    matching_subjects = [
        item for item in list_subjects(user_id)
        if item["name"].strip().casefold() == subject.strip().casefold()
    ]
    if not matching_subjects:
        choices = ", ".join(item["name"] for item in list_subjects(user_id))
        raise ValueError(
            f"'{subject}' is not an existing active subject."
            + (f" Choose one of: {choices}." if choices else " There are no active subjects yet.")
        )
    return start_study_session(
        user_id,
        matching_subjects[0]["id"],
        duration_minutes if duration_minutes is not None else 25,
        source=source,
        pomodoro=pomodoro,
    )


def stop_study_session_tool(user_id: str, source: str = "web") -> dict[str, Any]:
    owner_id, session = _get_open_session_for_tool(user_id, source)
    if session is None:
        raise ValueError("There is no open study session to stop.")
    return stop_study_session(owner_id, session["id"])


def _get_open_session_for_tool(
    user_id: str,
    source: str,
) -> tuple[str, Optional[dict[str, Any]]]:
    if source == "device":
        open_sessions = get_open_device_study_sessions()
        if len(open_sessions) > 1:
            raise ValueError("More than one device session is open. Please specify which session to control.")
        if open_sessions:
            session = open_sessions[0]
            return session["user_id"], session
    return user_id, get_open_study_session(user_id)


def pause_study_session_tool(user_id: str, source: str = "web") -> dict[str, Any]:
    owner_id, session = _get_open_session_for_tool(user_id, source)
    if session is None:
        raise ValueError("There is no open study session to pause.")
    return pause_study_session(owner_id, session["id"])


def resume_study_session_tool(user_id: str, source: str = "web") -> dict[str, Any]:
    owner_id, session = _get_open_session_for_tool(user_id, source)
    if session is None:
        raise ValueError("There is no open study session to resume.")
    return resume_study_session(owner_id, session["id"])


TOOL_HANDLERS = {
    "create_task": create_task,
    "get_tasks": list_tasks_tool,
    "search_tasks": search_tasks,
    "get_top_priority_task": get_top_priority_task,
    "get_user_overview": get_user_overview,
    "get_progress_summary": get_progress_summary,
    "get_voice_notes": list_voice_notes_tool,
    "save_voice_note": save_voice_note_tool,
    "complete_task": complete_task,
    "update_task": update_task,
    "delete_task": delete_task,
    "create_reminder": create_reminder,
    "get_schedule": list_upcoming_reminders,
    "search_reminders": search_reminders,
    "complete_reminder": complete_reminder,
    "delete_reminder": delete_reminder,
    "start_study_session": start_study_session_tool,
    "pause_study_session": pause_study_session_tool,
    "resume_study_session": resume_study_session_tool,
    "stop_study_session": stop_study_session_tool,
    "get_study_stats": get_study_stats,
    "get_task_stats": get_task_stats,
    "get_due_soon": get_due_soon,
    "list_subjects": list_subjects,
}


class AmbiguousTaskError(ValueError):
    def __init__(self, candidates: list[dict[str, Any]]):
        self.candidates = candidates
        labels = ", ".join(task.get("title", "Untitled task") for task in candidates)
        super().__init__(f"Several tasks match. Which one do you mean: {labels}?")


class DeleteConfirmationRequired(ValueError):
    def __init__(self, task: dict[str, Any]):
        self.task = task
        super().__init__(f"Please confirm deleting '{task.get('title', 'this task')}'.")


class AmbiguousReminderError(ValueError):
    def __init__(self, candidates: list[dict[str, Any]]):
        self.candidates = candidates
        labels = ", ".join(reminder.get("title", "Untitled reminder") for reminder in candidates)
        super().__init__(f"Several reminders match. Which one do you mean: {labels}?")


class DeleteReminderConfirmationRequired(ValueError):
    def __init__(self, reminder: dict[str, Any]):
        self.reminder = reminder
        super().__init__(f"Please confirm deleting '{reminder.get('title', 'this reminder')}'.")


def _validate_tool_arguments(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(arguments, dict):
        raise TypeError("Tool arguments must be an object.")
    tool_schema = next((schema for schema in TOOL_SCHEMAS if schema["name"] == name), None)
    if tool_schema is None:
        raise ValueError(f"Unknown tool: {name}")
    parameter_schema = tool_schema["parameters"]
    properties = parameter_schema["properties"]
    unknown = set(arguments) - set(properties)
    if unknown:
        raise ValueError(f"Unexpected {name} argument(s): {', '.join(sorted(unknown))}.")
    missing = set(parameter_schema["required"]) - set(arguments)
    if missing:
        raise ValueError(f"Missing required {name} argument(s): {', '.join(sorted(missing))}.")

    for key, value in arguments.items():
        field = properties[key]
        expected_types = field["type"]
        if isinstance(expected_types, str):
            expected_types = [expected_types]
        if value is None and "null" in expected_types:
            continue
        valid = (
            ("string" in expected_types and isinstance(value, str))
            or ("integer" in expected_types and isinstance(value, int) and not isinstance(value, bool))
            or ("boolean" in expected_types and isinstance(value, bool))
        )
        if not valid:
            raise TypeError(f"Argument '{key}' must be {' or '.join(expected_types)}.")
        lower_limit, upper_limit = TOOL_VALUE_LIMITS.get((name, key), (None, None))
        if isinstance(value, str):
            if (
                lower_limit is not None and len(value) < lower_limit
                or upper_limit is not None and len(value) > upper_limit
            ):
                raise ValueError(f"Argument '{key}' has an invalid length.")
        if isinstance(value, int) and not isinstance(value, bool):
            if (
                lower_limit is not None and value < lower_limit
                or upper_limit is not None and value > upper_limit
            ):
                raise ValueError(f"Argument '{key}' is outside its allowed range.")
        if "enum" in field and value not in field["enum"]:
            raise ValueError(f"Argument '{key}' must be one of: {', '.join(str(item) for item in field['enum'])}.")
    return {key: value for key, value in arguments.items() if value is not None}


def resolve_task_candidates(search_term: str, user_id: Optional[str]) -> list[dict[str, Any]]:
    term = search_term.strip().casefold()
    if not term:
        return []
    tasks = get_tasks(user_id)
    exact_id = [task for task in tasks if str(task.get("id", "")).casefold() == term]
    if exact_id:
        return exact_id
    exact_title = [task for task in tasks if str(task.get("title", "")).strip().casefold() == term]
    if exact_title:
        return exact_title
    return [
        task for task in tasks
        if term in str(task.get("title", "")).casefold()
        or str(task.get("title", "")).casefold() in term
    ]


def resolve_reminder_candidates(
    search_term: str,
    user_id: Optional[str],
    *,
    pending_only: bool = False,
) -> list[dict[str, Any]]:
    term = search_term.strip().casefold()
    if not term:
        return []
    if use_supabase() and (not user_id or user_id == "local-user"):
        raise ValueError("Sign in to access your saved reminders.")
    reminders = get_schedule(user_id)
    if pending_only:
        reminders = [
            reminder for reminder in reminders
            if str(reminder.get("status", "pending")).casefold() not in {"completed", "done"}
        ]
    exact_id = [item for item in reminders if str(item.get("id", "")).casefold() == term]
    if exact_id:
        return exact_id
    exact_title = [
        item for item in reminders if str(item.get("title", "")).strip().casefold() == term
    ]
    if exact_title:
        return exact_title
    target_date = resolve_calendar_date(search_term)
    if target_date:
        date_matches = []
        for reminder in reminders:
            remind_at = str(reminder.get("remind_at") or "")
            try:
                reminder_date = _calendar_date_filter(remind_at, "Reminder date")
                if "T" in remind_at or " " in remind_at:
                    reminder_date = manila_today(_parse_timestamp(remind_at))
            except (TypeError, ValueError):
                continue
            if reminder_date and reminder_date.isoformat() == target_date:
                date_matches.append(reminder)
        if date_matches:
            return date_matches
    return [
        item for item in reminders
        if term in str(item.get("title", "")).casefold()
        or str(item.get("title", "")).casefold() in term
    ]


def _validate_update_task_arguments(arguments: Any) -> dict[str, Any]:
    if not isinstance(arguments, dict) or set(arguments) != {"task_id", "fields"}:
        raise ValueError("update_task requires only task_id and fields.")
    task_id = arguments["task_id"]
    fields = arguments["fields"]
    if not isinstance(task_id, str) or not task_id.strip():
        raise TypeError("Argument 'task_id' must be a non-empty string.")
    if not isinstance(fields, dict) or not fields:
        raise TypeError("Argument 'fields' must be a non-empty object.")
    field_types = {
        "title": str,
        "subject": str,
        "subject_id": str,
        "notes": str,
        "due_date": str,
        "priority": str,
        "status": str,
    }
    unknown = set(fields) - set(field_types)
    if unknown:
        raise ValueError(f"Unexpected task field(s): {', '.join(sorted(unknown))}.")
    for key, value in fields.items():
        if key in {"subject_id", "due_date"} and value is None:
            continue
        if not isinstance(value, field_types[key]):
            raise TypeError(f"Task field '{key}' has an invalid value type.")
    return {"task_id": task_id, "fields": fields}


def call_tool(
    name: str,
    arguments: dict[str, Any],
    user_id: Optional[str] = None,
    *,
    confirm_delete: bool = False,
    confirm_delete_reminder: bool = False,
    source: str = "web",
    strict_subject: bool = False,
) -> Any:
    handler = TOOL_HANDLERS.get(name)
    if handler is None:
        raise ValueError(f"Unknown tool: {name}")
    normalized_arguments = dict(arguments) if isinstance(arguments, dict) else arguments
    optional_defaults = {
        "create_task": {"subject": None, "due_date": None, "priority": None, "notes": None},
        "create_reminder": {"remind_at": None},
        "start_study_session": {"duration_minutes": None, "pomodoro": False},
        "search_tasks": {
            "subject": None,
            "due_date": None,
            "overdue": None,
            "priority": None,
            "status": None,
            "query": None,
            "due_date_from": None,
            "due_date_to": None,
            "sort_by": "due_date",
            "sort_order": "asc",
            "limit": 20,
        },
        "get_tasks": {"status": "active"},
        "search_reminders": {
            "query": None,
            "date_from": None,
            "date_to": None,
            "status": "pending",
            "sort_by": "remind_at",
            "sort_order": "asc",
            "limit": 10,
        },
        "get_voice_notes": {
            "query": None,
            "date_from": None,
            "date_to": None,
            "sort_order": "desc",
            "limit": 5,
        },
        "get_study_stats": {"subject": None},
        "get_task_stats": {
            "period": "all_time",
            "subject": None,
            "status": None,
            "overdue_only": False,
        },
    }
    if isinstance(normalized_arguments, dict):
        for key, value in optional_defaults.get(name, {}).items():
            normalized_arguments.setdefault(key, value)
    if name == "update_task":
        tool_arguments = _validate_update_task_arguments(normalized_arguments)
    else:
        tool_arguments = _validate_tool_arguments(name, normalized_arguments)
    effective_user_id = None if user_id == "local-user" else user_id
    if name in {"complete_task", "delete_task", "update_task"}:
        candidates = resolve_task_candidates(tool_arguments["task_id"], effective_user_id)
        if not candidates:
            raise NotFoundError("I couldn't find a matching task.")
        if len(candidates) > 1:
            raise AmbiguousTaskError(candidates)
        tool_arguments["task_id"] = candidates[0]["id"]
        if name == "delete_task" and not confirm_delete:
            raise DeleteConfirmationRequired(candidates[0])
    if name in {"complete_reminder", "delete_reminder"}:
        candidates = resolve_reminder_candidates(
            tool_arguments["reminder_id"],
            effective_user_id,
            pending_only=name == "complete_reminder",
        )
        if not candidates:
            raise NotFoundError("I couldn't find a matching reminder.")
        if len(candidates) > 1:
            raise AmbiguousReminderError(candidates)
        tool_arguments["reminder_id"] = candidates[0]["id"]
        if name == "delete_reminder" and not confirm_delete_reminder:
            raise DeleteReminderConfirmationRequired(candidates[0])
    if name == "create_task":
        subjects = list_subjects(effective_user_id or "local-user")
        requested_subject = tool_arguments.get("subject")
        if not requested_subject:
            if strict_subject:
                choices = ", ".join(item["name"] for item in subjects)
                raise ValueError(
                    "Which existing subject should I use?"
                    + (f" Choose one of: {choices}." if choices else " There are no active subjects yet.")
                )
            requested_subject = "General"
        subject = next(
            (item for item in subjects if item["name"].strip().casefold() == requested_subject.strip().casefold()),
            None,
        )
        if subject is None and strict_subject:
            names = ", ".join(item["name"] for item in subjects)
            raise ValueError(
                f"'{requested_subject}' is not an existing active subject."
                + (f" Choose one of: {names}." if names else " There are no active subjects yet.")
            )
        if subject is not None:
            tool_arguments["subject"] = subject["name"]
            tool_arguments["subject_id"] = subject["id"]
    if effective_user_id and name in TOOL_HANDLERS:
        tool_arguments["user_id"] = effective_user_id
    if name in {
        "start_study_session",
        "pause_study_session",
        "resume_study_session",
        "stop_study_session",
    }:
        tool_arguments["source"] = source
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


def _resolve_task_id(task_id: str, user_id: Optional[str] = None) -> str:
    try:
        return str(UUID(task_id))
    except (AttributeError, TypeError, ValueError):
        return find_task_id(task_id, user_id) if user_id else find_task_id(task_id)


def parse_task_delete_request(text: str) -> Optional[str]:
    cleaned = text.strip()
    cleaned = re.sub(
        r"^(?:(?:hey|hi|okay|ok)\s+)?(?:kasarita[\s,:-]*)?",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"^(?:(?:can|could|would)\s+you\s+)?(?:please\s+)?",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    match = re.fullmatch(
        r"(?:delete|remove|cancel)\s+(?:(?:my|the|a|an)\s+)?task"
        r"(?:\s+(?:called|named|titled)\s+)?(?:\s+(?P<target>.*))?",
        cleaned,
        flags=re.IGNORECASE,
    )
    if match:
        return (match.groupdict().get("target") or "").strip(" .,;:!? ")
    return None


_STUDY_DURATION_PATTERN = re.compile(
    r"\b(?P<amount>\d+(?:\.\d+)?)\s*[- ]?\s*"
    r"(?P<unit>hours?|hrs?|h|minutes?|mins?|m)\b",
    re.IGNORECASE,
)
_STUDY_DURATION_PRESETS = (
    (re.compile(r"\bdeep\s+work\b", re.IGNORECASE), 90),
    (re.compile(r"\brest\s*(?:&|and)\s*review\b", re.IGNORECASE), 10),
    (re.compile(r"\bquick\s+burst\b", re.IGNORECASE), 15),
    (re.compile(r"\bpomodoro\b", re.IGNORECASE), 25),
)


def _parse_start_study_session_command(text: str) -> Optional[tuple[str, dict[str, Any]]]:
    match = re.fullmatch(
        r"(?:please\s+)?(?:start|begin)\s+(?:a\s+)?(?P<details>.+)",
        text.strip().strip(".,;:!? "),
        flags=re.IGNORECASE,
    )
    if not match:
        return None

    details = match.group("details")
    if not re.search(r"\b(?:session|timer)\b", details, flags=re.IGNORECASE):
        return None

    duration_match = _STUDY_DURATION_PATTERN.search(details)
    if duration_match:
        amount = float(duration_match.group("amount"))
        unit = duration_match.group("unit").casefold()
        duration_value = amount * 60 if unit.startswith("h") else amount
        if not duration_value.is_integer():
            return None
        duration_minutes = int(duration_value)
    else:
        duration_minutes = next(
            (minutes for pattern, minutes in _STUDY_DURATION_PRESETS if pattern.search(details)),
            25,
        )

    subject_details = _STUDY_DURATION_PATTERN.sub(" ", details)
    for pattern, _ in _STUDY_DURATION_PRESETS:
        subject_details = pattern.sub(" ", subject_details)
    subject_match = re.search(
        r"\b(?:for|in|with|on)\s+(?P<subject>.+)$",
        subject_details,
        flags=re.IGNORECASE,
    )
    subject = None
    if subject_match:
        subject = re.sub(
            r"\s+(?:for|in|with|on)\s*$",
            "",
            subject_match.group("subject"),
            flags=re.IGNORECASE,
        ).strip(" .,;:!? ")
    if subject == "":
        subject = None
    arguments = {
        "subject": subject,
        "duration_minutes": duration_minutes,
    }
    if re.search(r"\bpomodoro\b", details, flags=re.IGNORECASE):
        arguments["pomodoro"] = True
    return "start_study_session", arguments


def parse_task_search_request(text: str) -> Optional[dict[str, Any]]:
    cleaned = text.strip().strip(".,;:!? ")
    normalized = " ".join(cleaned.casefold().split())
    if not re.search(r"\btasks?\b", normalized):
        return None
    if re.match(
        r"^(?:(?:please|can you|could you)\s+)?"
        r"(?:add|create|new|set up|remember to|put on my task list|make a task|schedule tasks?|"
        r"i(?:['’]ve| have)\s+set up|"
        r"complete task|finish task|done with task|"
        r"mark task|delete task|remove task|cancel task)\b",
        normalized,
    ):
        return None

    search_text, due_date = extract_calendar_date(cleaned)
    filters: dict[str, Any] = {
        "subject": None,
        "due_date": due_date,
        "overdue": True if re.search(r"\boverdue\b", normalized) else None,
        "priority": None,
        "status": "all" if re.search(r"\ball\b", normalized) else None,
    }
    query_match = re.search(
        r"\b(?:tasks?\s+(?:about|mentioning|containing)|notes?\s+(?:about|mentioning|containing))\s+(.+)$",
        search_text,
        flags=re.IGNORECASE,
    )
    if query_match:
        filters["query"] = query_match.group(1).strip(" .,;:!? ")

    priority_match = re.search(r"\b(high|medium|low)[\s-]+priority\b", normalized)
    if priority_match:
        filters["priority"] = priority_match.group(1)

    status_patterns = (
        (r"\b(?:to[\s-]*do|todo|pending)\b", "pending"),
        (r"\bin[\s-]+progress\b", "in_progress"),
        (r"\b(?:completed|done|finished)\b", "completed"),
    )
    for pattern, task_status in status_patterns:
        if re.search(pattern, normalized):
            filters["status"] = task_status
            break

    subject_match = re.search(r"\bfor\s+(?P<subject>.+)$", search_text, flags=re.IGNORECASE)
    if subject_match:
        subject_text = re.split(
            r"\b(?:high|medium|low)[\s-]+priority\b"
            r"|\b(?:to[\s-]*do|todo|pending|in[\s-]+progress|completed|done|overdue)\b",
            subject_match.group("subject"),
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0]
        subject_text = re.sub(r"\b(?:that are|which are|with)\s*$", "", subject_text, flags=re.IGNORECASE)
        subject_text = re.sub(r"^(?:my|the|subject)\s+", "", subject_text, flags=re.IGNORECASE)
        subject_text = subject_text.strip(" .,;:!? ")
        if subject_text:
            filters["subject"] = subject_text

    return filters if any(value is not None for value in filters.values()) else None


def parse_task_completion_request(text: str) -> Optional[str]:
    cleaned = text.strip().strip(".,;:!? ")
    patterns = (
        r"^(?:please\s+)?(?:mark|complete|finish|check\s+off)\s+"
        r"(?:(?:my|the)\s+)?(?:task\s+)?(?P<target>.+?)"
        r"(?:\s+(?:as\s+)?(?:done|complete(?:d)?|finished))?$",
        r"^(?:i(?:['’]m| am)\s+)?(?:done|finished)\s+with\s+"
        r"(?:(?:my|the|a|an)\s+)?task(?:\s+(?P<target>.*))?$",
        r"^(?:i(?:['’]m| am)\s+)?(?:done|finished)\s+with\s+"
        r"(?:(?:my|the|a|an)\s+)?(?P<target>.+)$",
        r"^(?:i\s+)?(?:finished|completed)\s+"
        r"(?:(?:my|the|a|an)\s+)?task(?:\s+(?P<target>.*))?$",
    )
    for pattern in patterns:
        match = re.fullmatch(pattern, cleaned, flags=re.IGNORECASE)
        if match:
            target = (match.group("target") or "").strip(" .,;:!? ")
            target = re.sub(r"\s+(?:as\s+)?(?:done|complete(?:d)?|finished)$", "", target, flags=re.IGNORECASE)
            return target
    return None


def parse_reminder_action_request(text: str) -> Optional[tuple[str, str]]:
    cleaned = text.strip().strip(".,;:!? ")
    cleaned = re.sub(
        r"^(?:(?:hey|hi|okay|ok)\s+)?(?:kasarita[\s,:-]*)?",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"^(?:(?:can|could|would)\s+you\s+)?(?:please\s+)?",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    patterns = (
        (
            "complete_reminder",
            r"^(?:mark|complete|finish|check\s+off)\s+(?:(?:my|the)\s+)?reminder"
            r"(?:\s+(?:called|named|for|about)\s+)?(?P<target>.*?)"
            r"(?:\s+(?:as\s+)?(?:done|complete(?:d)?))?$",
        ),
        (
            "complete_reminder",
            r"^(?:i(?:['’]m| am)\s+)?(?:done|finished)\s+with\s+"
            r"(?:(?:my|the|a|an)\s+)?reminder"
            r"(?:\s+(?:called|named|for|about)\s+)?(?P<target>.*)$",
        ),
        (
            "delete_reminder",
            r"^(?:delete|remove|cancel)\s+(?:(?:my|the|a|an)\s+)?reminder"
            r"(?:\s+(?:called|named|for|about)\s+)?(?P<target>.*)$",
        ),
    )
    for action, pattern in patterns:
        match = re.fullmatch(pattern, cleaned, flags=re.IGNORECASE)
        if match:
            target = match.group("target").strip(" .,;:!? ")
            target = re.sub(
                r"\s+as\s+(?:done|complete(?:d)?)$",
                "",
                target,
                flags=re.IGNORECASE,
            )
            return action, target
    return None


def parse_reminder_search_request(text: str) -> Optional[dict[str, Any]]:
    cleaned = text.strip().strip(".,;:!? ")
    normalized = " ".join(cleaned.casefold().split())
    if not re.search(r"\b(?:reminders?|schedule)\b", normalized):
        return None
    if parse_reminder_action_request(cleaned):
        return None
    if re.match(r"^(?:please\s+)?(?:remind me|create|add|set)\b", normalized):
        return None
    date_text, target_date = extract_calendar_date(cleaned)
    if not re.search(r"\b(?:show|list|find|search|read|check|get|what|which|look)\b", normalized):
        if target_date is None and not re.search(
            r"\b(?:about|containing|mentioning|called|named)\b",
            normalized,
        ):
            return None
    status = "pending"
    if re.search(r"\b(?:completed|done)\b", normalized):
        status = "completed"
    elif re.search(r"\boverdue\b", normalized):
        status = "overdue"
    elif re.search(r"\ball\b", normalized):
        status = "all"

    query = None
    query_match = re.search(
        r"\b(?:about|containing|mentioning|called|named)\s+(.+)$",
        date_text,
        flags=re.IGNORECASE,
    )
    if query_match:
        query = query_match.group(1).strip(" .,;:!? ")
    elif target_date is None:
        query_match = re.search(
            r"\breminders?\s+for\s+(.+)$",
            date_text,
            flags=re.IGNORECASE,
        )
        if query_match:
            query = query_match.group(1).strip(" .,;:!? ")
    if target_date is None and query is None and status == "pending":
        return None

    return {
        "query": query,
        "date_from": target_date,
        "date_to": target_date,
        "status": status,
        "sort_by": "remind_at",
        "sort_order": "asc",
        "limit": 50,
    }


def is_general_analytics_request(text: str) -> bool:
    normalized = " ".join(text.casefold().split()).strip(".,;:!? ")
    return normalized in {
        "show my analytics",
        "show analytics",
        "my analytics",
        "show my stats",
        "what are my stats",
        "show my statistics",
        "show my progress",
        "what is my progress",
        "how is my progress",
        "how am i doing",
        "analytics",
        "statistics",
    }


def interpret_command(text: str) -> Optional[tuple[str, dict[str, Any]]]:
    if not text:
        return None

    cleaned = text.strip()
    normalized = " ".join(cleaned.lower().split())
    clean_no_punc = normalized.strip(".,;:!? ")
    timer_command = re.sub(
        r"^(?:(?:hey|hi|okay|ok)\s+)?kasarita[\s,:-]*",
        "",
        clean_no_punc,
        flags=re.IGNORECASE,
    )
    timer_command = re.sub(
        r"^(?:(?:please|can you|could you|would you|i want to|i would like to|i'd like to)\s+)+",
        "",
        timer_command,
        flags=re.IGNORECASE,
    )
    timer_command = re.sub(r"\s+(?:please|now)$", "", timer_command, flags=re.IGNORECASE)

    if re.fullmatch(
        r"(?:pause|hold)(?:\s+(?:my|the|a))?"
        r"(?:\s+(?:study|focus))?"
        r"(?:\s+(?:session|timer|study))?",
        timer_command,
    ):
        return "pause_study_session", {}

    if re.fullmatch(
        r"(?:resume|continue)(?:\s+(?:my|the|a))?"
        r"(?:\s+(?:study|focus))?"
        r"(?:\s+(?:session|timer|study))?",
        timer_command,
    ):
        return "resume_study_session", {}

    if re.fullmatch(
        r"(?:stop|end|finish)(?:\s+(?:my|the|a))?"
        r"(?:\s+(?:study|focus))?"
        r"(?:\s+(?:session|timer|study))?",
        timer_command,
    ):
        return "stop_study_session", {}

    if clean_no_punc in {
        "list subjects", "show subjects", "what are my subjects", "what subjects do i have",
    }:
        return "list_subjects", {}

    if re.fullmatch(r"(?:how long did i study|how much did i study)\s+(?:this\s+)?week", clean_no_punc):
        return "get_study_stats", {"period": "week"}
    if clean_no_punc in {"how long did i study today", "how much did i study today"}:
        return "get_study_stats", {"period": "today"}
    if clean_no_punc in {"how long have i studied", "how much have i studied", "total study time"}:
        return "get_study_stats", {"period": "all_time"}
    if re.search(r"\b(?:study|studied)\b", clean_no_punc) and re.search(
        r"\b(?:stats?|statistics|analytics)\b", clean_no_punc
    ):
        period = "today" if re.search(r"\btoday\b", clean_no_punc) else (
            "week" if re.search(r"\b(?:week|weekly)\b", clean_no_punc) else "all_time"
        )
        subject_match = re.search(r"\bfor\s+(.+)$", cleaned, flags=re.IGNORECASE)
        subject = subject_match.group(1).strip(" .,;:!? ") if subject_match else None
        if subject and subject.casefold() in {"today", "this week", "week", "all time"}:
            subject = None
        return "get_study_stats", {"period": period, "subject": subject}

    if re.search(r"\btasks?\b", clean_no_punc) and re.search(
        r"\b(?:stats?|statistics|analytics|counts?|how many)\b", clean_no_punc
    ):
        period = "today" if re.search(r"\btoday\b", clean_no_punc) else (
            "week" if re.search(r"\b(?:week|weekly)\b", clean_no_punc) else "all_time"
        )
        task_status = None
        if re.search(r"\b(?:completed|done)\b", clean_no_punc):
            task_status = "completed"
        elif re.search(r"\b(?:to[\s-]*do|todo|pending)\b", clean_no_punc):
            task_status = "pending"
        elif re.search(r"\bin[\s-]+progress\b", clean_no_punc):
            task_status = "in_progress"
        subject_match = re.search(r"\bfor\s+(.+)$", cleaned, flags=re.IGNORECASE)
        subject = subject_match.group(1).strip(" .,;:!? ") if subject_match else None
        if subject and subject.casefold() in {"today", "this week", "week", "all time"}:
            subject = None
        return "get_task_stats", {
            "period": period,
            "subject": subject,
            "status": task_status,
            "overdue_only": bool(re.search(r"\boverdue\b", clean_no_punc)),
        }

    if clean_no_punc in {
        "what is due soon", "what tasks are due soon", "show tasks due soon",
        "what do i need to do this week",
    }:
        return "get_due_soon", {"days": 7}

    reminder_search = parse_reminder_search_request(cleaned)
    if reminder_search is not None:
        return "search_reminders", reminder_search

    completion_target = parse_task_completion_request(cleaned)
    if completion_target is not None:
        return "complete_task", {"task_id": completion_target}

    task_search = parse_task_search_request(cleaned)
    if task_search is not None:
        return "search_tasks", task_search

    if clean_no_punc in {
        "show my voice notes", "list my voice notes", "what are my voice notes",
        "read my voice notes", "view my voice notes",
    }:
        return "get_voice_notes", {}

    if re.search(r"\bvoice\s+notes?\b", clean_no_punc) and re.search(
        r"\b(?:find|search|show|list|read|get|what)\b", clean_no_punc
    ):
        search_text, note_date = extract_calendar_date(cleaned)
        note_query = None
        note_match = re.search(
            r"\b(?:about|containing|mentioning)\s+(.+)$",
            search_text,
            flags=re.IGNORECASE,
        )
        if note_match:
            note_query = note_match.group(1).strip(" .,;:!? ")
        return "get_voice_notes", {
            "query": note_query,
            "date_from": note_date,
            "date_to": note_date,
            "sort_order": "desc",
            "limit": 5,
        }

    if (
        clean_no_punc in {
            "what is my top priority task", "what's my top priority task",
            "what should i work on first", "what should i focus on first",
            "which task should i do first", "what is my most important task",
            "what task is most important",
        }
        or re.fullmatch(
            r"(?:what|which) is my (?:highest|top|most important) priority task",
            clean_no_punc,
        )
    ):
        return "get_top_priority_task", {}

    if clean_no_punc in {"what is my level", "what level am i"}:
        return "get_progress_summary", {"scope": "level"}
    if clean_no_punc in {"what is my streak", "how long is my streak"}:
        return "get_progress_summary", {"scope": "streak"}
    if clean_no_punc in {"how much xp do i have", "how many xp do i have"}:
        return "get_progress_summary", {"scope": "xp"}
    if clean_no_punc in {"what are my quests", "show my quests", "what quests do i have"}:
        return "get_progress_summary", {"scope": "quests"}
    if clean_no_punc in {"what achievements have i unlocked", "show my achievements"}:
        return "get_progress_summary", {"scope": "achievements"}
    if clean_no_punc in {
        "show my overall profile",
        "give me an overall overview",
        "show my complete overview",
        "summarize my full profile",
    }:
        return "get_user_overview", {}

    start_text = re.sub(
        r"^(?:(?:hey|hi|okay|ok)\s+)?kasarita[\s,:-]*",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    start_text = re.sub(
        r"^(?:(?:please|can you|could you|would you|i want to|i would like to|i'd like to)\s+)+",
        "",
        start_text,
        flags=re.IGNORECASE,
    )
    start_command = _parse_start_study_session_command(start_text)
    if start_command:
        return start_command

    reminder_pattern = (
        r"^(can\s+you\s+|could\s+you\s+|please\s+)?"
        r"(remind\s+me(?:\s+to)?|create\s+(a\s+)?reminder|add\s+(a\s+)?reminder|set\s+(a\s+)?reminder)"
        r"[,:\-\s]+\s*"
    )
    if re.search(reminder_pattern, normalized):
        title = re.sub(reminder_pattern, "", cleaned, flags=re.IGNORECASE).strip(".,;:!? ")
        title = re.sub(r"^(?:to|for)\s+", "", title, flags=re.IGNORECASE)
        title, remind_at = extract_calendar_date(title)
        title, reminder_time = extract_reminder_time(title)
        if reminder_time:
            remind_date = remind_at or manila_today().isoformat()
            remind_at = f"{remind_date}T{reminder_time}"
        title = _clean_item_title(title)
        if title:
            return "create_reminder", {"title": title, "remind_at": remind_at}

    subject_task_pattern = (
        r"^(?:please\s+)?(?:add|create|set\s+up|new)\s+"
        r"(?P<subject>math|maths|coding|study|database|networking|lab)\s+"
        r"(?P<title>.+)$"
    )
    subject_task_match = re.match(subject_task_pattern, cleaned, flags=re.IGNORECASE)
    if subject_task_match:
        subject = subject_task_match.group("subject")
        subject = "Math" if subject.casefold() in {"math", "maths"} else subject.title()
        title, due_date = extract_calendar_date(subject_task_match.group("title"))
        title = re.sub(r"^tasks?[,:\-\s]+", "", title, flags=re.IGNORECASE)
        title = _clean_item_title(title)
        if title:
            return "create_task", {"title": title, "subject": subject, "due_date": due_date}

    create_pattern = (
        r"^(?:(?:can\s+you\s+|could\s+you\s+|please\s+)?"
        r"(add\s+(a\s+)?tasks?(\s+to)?|create\s+(a\s+)?tasks?(\s+to)?|new\s+tasks?(\s+to)?|"
        r"set\s+up|remember\s+to|put\s+on\s+my\s+task\s+list|"
        r"make\s+a\s+task|schedule\s+tasks?|todo)|i(?:['’]ve| have)\s+set\s+up)"
        r"[,:\-\s]+\s*"
    )
    if re.search(create_pattern, normalized):
        title = re.sub(create_pattern, "", cleaned, flags=re.IGNORECASE).strip(".,;:!? ")
        title = re.sub(r"^(?:a|the)\s+", "", title, flags=re.IGNORECASE)
        title = re.sub(r"^tasks?\s+(?:to\s+)?", "", title, flags=re.IGNORECASE)
        title, due_date = extract_calendar_date(title)
        subject_match = re.search(
            r"\bunder\s+(?:(?:the\s+)?subject\s+)?(?P<subject>.+?)"
            r"(?=\s+with\s+(?:low|medium|high)\s+priority\b|[.,;!?]|$)",
            title,
            flags=re.IGNORECASE,
        )
        subject = (
            subject_match.group("subject").strip(" .,;:!? ")
            if subject_match else None
        )
        named_title = re.search(
            r"\bname\s+of\s+(?:the\s+)?task\s+is\s+(.+)$",
            title,
            flags=re.IGNORECASE,
        )
        if named_title:
            title = named_title.group(1).strip(" .,;:!? ")
        elif subject_match:
            title = title[:subject_match.start()].strip(" .,;:!? ")
        priority_match = re.search(
            r"\b(low|medium|high)[\s-]+priority\b",
            normalized,
        )
        priority = priority_match.group(1) if priority_match else None
        title = re.sub(
            r"\b(?:low|medium|high)[\s-]+priority\b",
            "",
            title,
            flags=re.IGNORECASE,
        ).strip(" .,;:!? ")
        title = _clean_item_title(title)
        if title:
            arguments = {"title": title, "due_date": due_date}
            if subject:
                arguments["subject"] = subject
            if priority:
                arguments["priority"] = priority
            return "create_task", arguments

    complete_pattern = (
        r"^(can\s+you\s+|could\s+you\s+|please\s+)?"
        r"(complete\s+task|finish\s+task|done\s+with\s+task|check\s+off\s+task|mark\s+task)"
        r"[,:\-\s]+\s*"
    )
    if re.search(complete_pattern, normalized):
        raw_target = re.sub(complete_pattern, "", cleaned, flags=re.IGNORECASE).strip(".,;:!? ")
        raw_target = re.sub(r"\s+(as\s+)?(completed|done)$", "", raw_target, flags=re.IGNORECASE).strip(".,;:!? ")
        if raw_target:
            return "complete_task", {"task_id": raw_target}

    delete_target = parse_task_delete_request(cleaned)
    if delete_target:
        return "delete_task", {"task_id": delete_target}

    if (
        clean_no_punc in {"show my tasks", "list my tasks", "what are my tasks", "show tasks", "list tasks", "get tasks", "get my tasks", "check my tasks", "view tasks", "my tasks", "what tasks do i have", "display tasks"}
        or re.match(r"^(can\s+you\s+|could\s+you\s+|please\s+)?(show|list|view|check|get|display)\s+(my\s+)?tasks$", clean_no_punc)
    ):
        return "get_tasks", {}

    if (
        clean_no_punc in {"show my schedule", "show my reminders", "what is my schedule", "what are my reminders", "show schedule", "list schedule", "view schedule"}
        or re.match(r"^(can\s+you\s+|could\s+you\s+|please\s+)?(show|list|view|check|get|display)\s+(my\s+)?(schedule|reminders)$", clean_no_punc)
    ):
        return "get_schedule", {}

    return None
