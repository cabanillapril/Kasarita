from datetime import datetime, timedelta, timezone
import json
import sqlite3

import app.main as main
import app.mcp as mcp
from app.main import app
from fastapi.testclient import TestClient


client = TestClient(app)


def configure_local_database(tmp_path, monkeypatch, seed_math=True):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "study-features.db"))
    monkeypatch.setattr(main, "current_user", lambda request: {"id": "student-1"})
    if seed_math:
        mcp.create_subject("student-1", "Math")


def test_new_account_starts_without_default_subjects(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch, seed_math=False)

    response = client.get("/subjects")

    assert response.status_code == 200
    assert response.json()["subjects"] == []


def test_subjects_import_legacy_names_once_and_support_archive(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch, seed_math=False)
    mcp.initialize_database()
    with mcp.connect() as connection:
        connection.execute(
            "INSERT INTO study_progress (user_id, progress_json, updated_at) VALUES (?, ?, ?)",
            (
                "student-1",
                '{"xp": 42, "subjects": ["Coding", "Math", "Biology"], "subjectTime": {"Math": 25}}',
                "2025-01-01T00:00:00+00:00",
            ),
        )

    response = client.get("/subjects")

    assert response.status_code == 200
    subjects = response.json()["subjects"]
    assert {item["name"] for item in subjects} >= {"Coding", "Math", "Biology"}
    assert len({item["name"].casefold() for item in subjects}) == len(subjects)
    math = next(item for item in subjects if item["name"] == "Math")

    archived = client.post(f"/subjects/{math['id']}/archive")
    assert archived.status_code == 200
    assert archived.json()["subject"]["archived_at"]
    assert "Math" not in {item["name"] for item in client.get("/subjects").json()["subjects"]}
    assert "Math" in {
        item["name"]
        for item in client.get("/subjects", params={"include_archived": "true"}).json()["subjects"]
    }

    mcp.save_study_progress("student-1", {"xp": 50})
    assert "Math" not in {item["name"] for item in client.get("/subjects").json()["subjects"]}


def test_tasks_persist_subject_id_and_notes(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    subjects = client.get("/subjects").json()["subjects"]
    math = next(item for item in subjects if item["name"] == "Math")

    created = client.post(
        "/tasks",
        json={"arguments": {
            "title": "Geometry practice",
            "subject_id": math["id"],
            "subject": "Math",
            "notes": "Review triangles",
        }},
    )
    assert created.status_code == 200
    task = created.json()["task"]
    assert task["subject_id"] == math["id"]
    assert task["notes"] == "Review triangles"

    updated = client.patch(
        f"/tasks/{task['id']}",
        json={"arguments": {"notes": "Review proofs"}},
    )
    assert updated.json()["task"]["notes"] == "Review proofs"
    saved = next(item for item in client.get("/tasks").json()["tasks"] if item["id"] == task["id"])
    assert saved["notes"] == "Review proofs"
    assert saved["subject_id"] == math["id"]


def test_study_sessions_persist_pause_time_and_reject_second_open_session(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    now = [datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc)]
    monkeypatch.setattr(mcp, "utc_now", lambda: now[0])
    math = next(item for item in client.get("/subjects").json()["subjects"] if item["name"] == "Math")

    started = client.post(
        "/study-sessions",
        json={"subject_id": math["id"], "duration_minutes": 25},
    )
    assert started.status_code == 201
    session = started.json()["session"]
    open_timer = client.get("/study-sessions/open").json()["session"]
    assert open_timer["remaining_seconds"] == 25 * 60
    assert open_timer["is_paused"] is False

    rejected = client.post(
        "/study-sessions",
        json={"subject_id": math["id"], "duration_minutes": 25},
    )
    assert rejected.status_code == 409, rejected.text

    now[0] += timedelta(minutes=10)
    paused = client.post(f"/study-sessions/{session['id']}/pause")
    assert paused.status_code == 200
    open_timer = client.get("/study-sessions/open").json()["session"]
    assert open_timer["remaining_seconds"] == 15 * 60
    assert open_timer["is_paused"] is True
    now[0] += timedelta(minutes=5)
    resumed = client.post(f"/study-sessions/{session['id']}/resume")
    assert resumed.status_code == 200
    open_timer = client.get("/study-sessions/open").json()["session"]
    assert open_timer["remaining_seconds"] == 15 * 60
    assert open_timer["is_paused"] is False
    now[0] += timedelta(minutes=15)
    stopped = client.post(f"/study-sessions/{session['id']}/stop")

    assert stopped.status_code == 200
    assert stopped.json()["session"]["minutes"] == 25
    assert client.get("/study-sessions/open").json()["session"] is None
    history = client.get("/study-sessions").json()["sessions"]
    assert len(history) == 1
    assert history[0]["subject_name"] == "Math"
    assert history[0]["minutes"] == 25


def test_stopping_a_completed_study_session_is_idempotent(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    now = [datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc)]
    monkeypatch.setattr(mcp, "utc_now", lambda: now[0])
    subject = client.get("/subjects").json()["subjects"][0]
    started = client.post(
        "/study-sessions",
        json={"subject_id": subject["id"], "duration_minutes": 1},
    )
    session = started.json()["session"]

    now[0] += timedelta(minutes=1)
    first_stop = client.post(f"/study-sessions/{session['id']}/stop")
    repeated_stop = client.post(f"/study-sessions/{session['id']}/stop")

    assert first_stop.status_code == 200
    assert repeated_stop.status_code == 200
    assert repeated_stop.json()["session"] == first_stop.json()["session"]


def test_device_timer_pause_avoids_duplicate_session_and_subject_reads(monkeypatch):
    session_id = "00000000-0000-0000-0000-000000000001"
    session = {
        "id": session_id,
        "user_id": "student-1",
        "subject_id": "subject-1",
        "started_at": "2025-01-01T00:00:00+00:00",
        "ended_at": None,
        "duration_minutes": 25,
        "paused_at": None,
        "paused_seconds": 0,
        "minutes": None,
    }
    subject = {
        "id": "subject-1",
        "user_id": "student-1",
        "name": "Math",
        "archived_at": None,
        "created_at": "2025-01-01T00:00:00+00:00",
    }
    calls = []

    def fake_supabase_request(method, table, **kwargs):
        calls.append((method, table))
        if method == "GET" and table == "study_sessions":
            return [session.copy()]
        if method == "GET" and table == "subjects":
            return [subject]
        if method == "PATCH" and table == "study_sessions":
            session.update(kwargs["json"])
            return [session.copy()]
        raise AssertionError(f"Unexpected Supabase request: {method} {table}")

    monkeypatch.setattr(main, "current_user", lambda request: {"id": "student-1"})
    monkeypatch.setattr(mcp, "use_supabase", lambda: True)
    monkeypatch.setattr(mcp, "supabase_request", fake_supabase_request)

    response = client.post(f"/study-sessions/{session_id}/pause")

    assert response.status_code == 200
    assert response.json()["session"]["subject_name"] == "Math"
    assert response.json()["session"]["paused_at"]
    assert calls == [
        ("GET", "study_sessions"),
        ("GET", "subjects"),
        ("PATCH", "study_sessions"),
    ]


def test_start_study_session_reuses_subject_lookup_for_response(monkeypatch):
    subject = {
        "id": "subject-1",
        "user_id": "student-1",
        "name": "Math",
        "archived_at": None,
        "created_at": "2025-01-01T00:00:00+00:00",
    }
    calls = []

    def fake_supabase_request(method, table, **kwargs):
        calls.append((method, table))
        if method == "GET" and table == "subjects":
            return [subject]
        if method == "GET" and table == "study_sessions":
            return []
        if method == "POST" and table == "study_sessions":
            return [kwargs["json"]]
        raise AssertionError(f"Unexpected Supabase request: {method} {table}")

    monkeypatch.setattr(mcp, "use_supabase", lambda: True)
    monkeypatch.setattr(mcp, "supabase_request", fake_supabase_request)

    session = mcp.start_study_session("student-1", "subject-1")

    assert session["subject_name"] == "Math"
    assert calls == [
        ("GET", "subjects"),
        ("GET", "study_sessions"),
        ("POST", "study_sessions"),
    ]


def test_update_task_uses_uuid_without_fetching_all_tasks(monkeypatch):
    task_id = "00000000-0000-0000-0000-000000000002"
    calls = []

    def fake_supabase_request(method, table, **kwargs):
        calls.append((method, table))
        if method == "GET" and table == "tasks":
            return [{"status": "pending", "completed_on": None}]
        if method == "PATCH" and table == "tasks":
            return [{"id": task_id, **kwargs["json"]}]
        raise AssertionError(f"Unexpected Supabase request: {method} {table}")

    def unexpected_task_search(*args, **kwargs):
        raise AssertionError("UUID task IDs should not require a task-list lookup.")

    monkeypatch.setattr(mcp, "use_supabase", lambda: True)
    monkeypatch.setattr(mcp, "supabase_request", fake_supabase_request)
    monkeypatch.setattr(mcp, "find_task_id", unexpected_task_search)

    task = mcp.update_task(task_id, {"status": "completed"}, "student-1")

    assert task["status"] == "completed"
    assert calls == [("GET", "tasks"), ("PATCH", "tasks")]


def test_cancel_removes_open_session_without_history(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    math = next(item for item in client.get("/subjects").json()["subjects"] if item["name"] == "Math")
    started = client.post(
        "/study-sessions",
        json={"subject_id": math["id"], "duration_minutes": 25},
    )

    cancelled = client.delete(f"/study-sessions/{started.json()['session']['id']}")

    assert cancelled.status_code == 200
    assert client.get("/study-sessions/open").json()["session"] is None
    assert client.get("/study-sessions").json()["sessions"] == []


def test_calendar_dates_use_manila_day_boundary():
    utc_instant = datetime(2025, 1, 1, 16, 30, tzinfo=timezone.utc)

    today = mcp.manila_today(utc_instant)

    assert today.isoformat() == "2025-01-02"
    assert mcp.resolve_calendar_date("today", today=today) == "2025-01-02"


def test_xp_is_server_owned_idempotent_and_scoped_to_user(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    user_id = ["student-1"]
    monkeypatch.setattr(main, "current_user", lambda request: {"id": user_id[0]})

    created = client.post(
        "/tasks",
        json={"arguments": {"title": "Already completed", "status": "completed"}},
    )
    task = created.json()["task"]
    assert mcp._get_xp_total("student-1") == 10

    client.patch(
        f"/tasks/{task['id']}",
        json={"arguments": {"status": "pending"}},
    )
    client.patch(
        f"/tasks/{task['id']}",
        json={"arguments": {"status": "completed"}},
    )
    assert mcp._get_xp_total("student-1") == 10

    client.put(
        "/progress",
        json={"progress": {
            "xp": 9999,
            "streak": 99,
            "achievements": [{"id": "ach_1", "unlocked": True}],
        }},
    )
    assert client.get("/progress").json()["progress"]["xp"] == 10

    user_id[0] = "student-2"
    assert client.get("/progress").json()["progress"]["xp"] == 0
    user_id[0] = "student-1"
    assert client.get("/progress").json()["progress"]["xp"] == 10


def test_daily_task_xp_cap_is_150_per_user(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)

    for index in range(16):
        mcp.create_task(
            f"Completed task {index}",
            status="completed",
            user_id="student-1",
        )

    assert mcp._get_xp_total("student-1") == 150
    assert mcp._get_xp_total("student-2") == 0


def test_legacy_xp_is_imported_once_from_local_progress(tmp_path, monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    database = tmp_path / "legacy-xp.db"
    monkeypatch.setenv("KASARITA_DB_PATH", str(database))
    with sqlite3.connect(database) as connection:
        connection.execute(
            "CREATE TABLE study_progress (user_id TEXT PRIMARY KEY, progress_json TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO study_progress VALUES (?, ?, ?)",
            (
                "student-1",
                json.dumps({
                    "xp": 425,
                    "streak": 4,
                    "lastStudyDate": "2025-01-01",
                    "achievements": [{"id": "ach_1", "unlocked": True}],
                }),
                "2025-01-01T00:00:00+00:00",
            ),
        )

    mcp.initialize_database()
    mcp.initialize_database()

    assert mcp._get_xp_total("student-1") == 425
    with mcp.connect() as connection:
        legacy = connection.execute(
            "SELECT amount FROM xp_events WHERE user_id = ? AND source_type = 'legacy' AND source_id = 'v1'",
            ("student-1",),
        ).fetchone()
    assert legacy["amount"] == 425


def test_daily_quests_reset_by_manila_date(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    today = [mcp.date(2026, 12, 29)]
    monkeypatch.setattr(mcp, "manila_today", lambda now=None: today[0])

    for index in range(5):
        mcp.create_task(
            f"Quest task {index}",
            status="completed",
            user_id="student-1",
        )
    first_day = mcp.refresh_gamification("student-1")
    daily = next(quest for quest in first_day["quests"] if quest["id"] == "q_1")
    assert daily["completed"] is True
    assert daily["progress"] == 2
    assert mcp._xp_event_exists("student-1", "quest", "q_1:2026-12-29")

    today[0] += timedelta(days=1)
    next_day = mcp.refresh_gamification("student-1")
    daily = next(quest for quest in next_day["quests"] if quest["id"] == "q_1")
    assert daily["completed"] is False
    assert daily["progress"] == 0
    weekly = next(quest for quest in next_day["quests"] if quest["id"] == "q_3")
    assert weekly["completed"] is True

    today[0] += timedelta(days=6)
    next_week = mcp.refresh_gamification("student-1")
    weekly = next(quest for quest in next_week["quests"] if quest["id"] == "q_3")
    assert weekly["completed"] is False
    assert weekly["progress"] == 0


def test_sessions_under_ten_active_minutes_do_not_award_session_xp(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    now = [datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc)]
    monkeypatch.setattr(mcp, "utc_now", lambda: now[0])
    subject = client.get("/subjects").json()["subjects"][0]
    started = client.post(
        "/study-sessions",
        json={"subject_id": subject["id"], "duration_minutes": 25},
    )
    session = started.json()["session"]

    now[0] += timedelta(minutes=9, seconds=59)
    stopped = client.post(f"/study-sessions/{session['id']}/stop")

    assert stopped.status_code == 200
    assert mcp._get_xp_total("student-1") == 0
    assert mcp._get_gamification_state("student-1")["streak"] == 0


def test_study_session_can_be_stopped_before_one_active_minute(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    now = [datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc)]
    monkeypatch.setattr(mcp, "utc_now", lambda: now[0])
    subject = client.get("/subjects").json()["subjects"][0]
    started = client.post(
        "/study-sessions",
        json={"subject_id": subject["id"], "duration_minutes": 25},
    )
    session = started.json()["session"]

    now[0] += timedelta(seconds=10)
    stopped = client.post(f"/study-sessions/{session['id']}/stop")

    assert stopped.status_code == 200
    assert stopped.json()["session"]["minutes"] == 1
    assert client.get("/study-sessions/open").json()["session"] is None


def test_streak_is_rebuilt_from_persisted_sessions_on_progress_refresh(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    clock = [datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc)]
    monkeypatch.setattr(mcp, "utc_now", lambda: clock[0])
    monkeypatch.setattr(
        mcp,
        "manila_today",
        lambda instant=None: (instant or clock[0]).astimezone(mcp.MANILA).date(),
    )
    subject = client.get("/subjects").json()["subjects"][0]
    session = mcp.start_study_session(
        "student-1",
        subject["id"],
        duration_minutes=25,
    )
    clock[0] += timedelta(minutes=10)
    mcp._update_session(
        "student-1",
        session["id"],
        {
            "ended_at": clock[0].isoformat(),
            "paused_at": None,
            "paused_seconds": 0,
            "minutes": 10,
        },
    )
    saved_session = mcp.get_study_session("student-1", session["id"])
    assert mcp._active_session_seconds(saved_session) == 600

    refreshed = mcp.refresh_gamification("student-1")

    assert refreshed["streak"] == 1
    assert refreshed["lastStudyDate"] == "2025-01-01"


def test_device_timer_is_visible_and_scoped_to_the_signed_in_user(tmp_path, monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "device-timer.db"))
    token = "shared-device-secret"
    monkeypatch.setenv("KASARITA_DEVICE_TOKEN", token)
    monkeypatch.setattr(
        main,
        "device_sessions",
        {
            "esp32-s3": {
                "user": {"id": "student-A", "name": "Student A"},
                "chip_uid": "AAAA",
                "last_activity_at": main.time.time(),
            }
        },
    )
    mcp.initialize_database()
    mcp.create_subject("student-A", "Math")
    now = [datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc)]
    monkeypatch.setattr(mcp, "utc_now", lambda: now[0])
    headers = {"X-Device-Token": token, "X-Device-Id": "esp32-s3"}

    subject = client.get("/subjects", headers=headers).json()["subjects"][0]
    started = client.post(
        "/study-sessions",
        headers=headers,
        json={"subject_id": subject["id"], "duration_minutes": 25},
    )
    session = started.json()["session"]
    assert session["source"] == "device"

    open_timer = client.get("/study-sessions/open", headers=headers).json()["session"]
    assert open_timer["id"] == session["id"]
    assert open_timer["remaining_seconds"] == 25 * 60

    main.device_sessions["esp32-s3"] = {
        "user": {"id": "student-B", "name": "Student B"},
        "chip_uid": "BBBB",
        "last_activity_at": main.time.time(),
    }
    open_timer_for_b = client.get("/study-sessions/open", headers=headers).json()["session"]
    stop_a_session_as_b = client.post(
        f"/study-sessions/{session['id']}/stop",
        headers=headers,
    )

    assert open_timer_for_b is None
    assert stop_a_session_as_b.status_code == 404


def test_deep_focus_requires_one_session_of_thirty_active_minutes(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    clock = [datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc)]
    monkeypatch.setattr(mcp, "utc_now", lambda: clock[0])
    monkeypatch.setattr(
        mcp,
        "manila_today",
        lambda instant=None: (instant or clock[0]).astimezone(mcp.MANILA).date(),
    )
    subject = client.get("/subjects").json()["subjects"][0]

    first = mcp.start_study_session("student-1", subject["id"], duration_minutes=45)
    clock[0] += timedelta(minutes=29, seconds=59)
    mcp.stop_study_session("student-1", first["id"])
    progress = mcp.refresh_gamification("student-1")
    deep_focus = next(item for item in progress["achievements"] if item["id"] == "ach_3")
    assert deep_focus["unlocked"] is False

    second = mcp.start_study_session("student-1", subject["id"], duration_minutes=45)
    clock[0] += timedelta(minutes=30)
    mcp.stop_study_session("student-1", second["id"])
    progress = mcp.refresh_gamification("student-1")
    deep_focus = next(item for item in progress["achievements"] if item["id"] == "ach_3")
    assert deep_focus["unlocked"] is True
