import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import main, mcp


client = TestClient(main.app)
PHRASE_CASES = json.loads(
    (Path(__file__).parent / "chat_router_phrases.json").read_text(encoding="utf-8")
)


def configure_local_database(tmp_path, monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "chat-router.db"))
    monkeypatch.setattr(main, "current_user", lambda request: {"id": "student-1"})


def test_fallback_phrase_set_pass_rate(monkeypatch, capsys):
    today = date(2026, 12, 29)
    monkeypatch.setattr(mcp, "manila_today", lambda now=None: today)
    failures = []
    for case in PHRASE_CASES:
        actual = mcp.interpret_command(case["text"])
        expected = (case["tool"], case["arguments"])
        if actual != expected:
            failures.append((case["text"], expected, actual))
    passed = len(PHRASE_CASES) - len(failures)
    pass_rate = passed / len(PHRASE_CASES) * 100
    print(f"Chat fallback phrase set: {passed}/{len(PHRASE_CASES)} passed ({pass_rate:.1f}%).")
    assert not failures, failures
    assert len(PHRASE_CASES) >= 50
    assert mcp.interpret_command("I need to understand recursion") is None


def test_voice_command_fallbacks_are_english_only():
    for phrase in (
        "magdagdag ng Math task homework bukas",
        "pakita ang tasks ko",
        "simulan ang study session sa Math",
        "i-pause muna ang timer",
        "paalalahanan mo ako na magpasa ng assignment bukas",
    ):
        assert mcp.interpret_command(phrase) is None

    assert main._confirmation_value("sige") is None
    assert main._confirmation_value("hindi") is None
    assert main._confirmation_value("yes") is True
    assert main._confirmation_value("no") is False


def test_pause_request_is_not_routed_to_stop_before_one_minute(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    now = [datetime(2026, 12, 29, 1, 0, tzinfo=timezone.utc)]
    monkeypatch.setattr(mcp, "utc_now", lambda: now[0])
    subject = next(item for item in mcp.list_subjects("student-1") if item["name"] == "Math")
    session = mcp.start_study_session("student-1", subject["id"], duration_minutes=25)

    async def misrouted_stop_completion(base_url, payload):
        return {
            "message": {
                "tool_calls": [{
                    "function": {
                        "name": "stop_study_session",
                        "arguments": "{}",
                    },
                }],
            },
        }

    monkeypatch.setattr(main, "request_ai_completion", misrouted_stop_completion)
    response = client.post(
        "/chat",
        json={"text": "Kasarita, please pause my study session"},
    )

    assert response.status_code == 200
    assert response.json()["reply"] == "I paused your study session for Math."
    assert mcp.get_study_session("student-1", session["id"])["paused_at"] == now[0].isoformat()


def test_chat_start_uses_named_and_custom_session_durations(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    assert any(item["name"] == "Database" for item in mcp.list_subjects("student-1"))

    async def wrong_duration_completion(base_url, payload):
        return {
            "message": {
                "tool_calls": [{
                    "function": {
                        "name": "start_study_session",
                        "arguments": '{"subject":"Database","duration_minutes":25}',
                    },
                }],
            },
        }

    monkeypatch.setattr(main, "request_ai_completion", wrong_duration_completion)
    for text, expected_minutes in (
        ("start a deep work session with Database", 90),
        ("start a 5-minute study session for Database", 5),
        ("start a 2 hour study session with Database", 120),
    ):
        response = client.post("/chat", json={"text": text})
        assert response.status_code == 200
        session = mcp.get_open_study_session("student-1")
        assert session["duration_minutes"] == expected_minutes
        mcp.cancel_study_session("student-1", session["id"])


def test_chat_requests_subject_and_keeps_custom_duration(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    main.pending_study_sessions.pop("student-1", None)
    first = client.post("/chat", json={"text": "start a 5 minute study session"})

    assert first.status_code == 200
    assert first.json()["status"] == "ok"
    assert "5-minute session" in first.json()["reply"]
    assert "Database" in first.json()["reply"]

    started = client.post("/chat", json={"text": "Database"})

    assert started.status_code == 200
    assert started.json()["reply"] == "I started a 5-minute study session for Database."
    session = mcp.get_open_study_session("student-1")
    assert session["duration_minutes"] == 5
    mcp.cancel_study_session("student-1", session["id"])


def test_audio_subject_clarification_is_successful_and_keeps_custom_duration(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    main.pending_study_sessions.pop("student-1", None)
    monkeypatch.setenv("KASARITA_DEVICE_TOKEN", "test-device-token")
    transcripts = iter(("start a 5 minute study session", "Database"))
    monkeypatch.setattr(main, "transcribe_pcm", lambda audio_bytes: next(transcripts))
    headers = {
        "Content-Type": "audio/pcm",
        "X-Device-Id": "esp32-s3",
        "X-Device-Token": "test-device-token",
    }

    clarification = client.post("/audio", content=b"\x00\x00", headers=headers)
    started = client.post("/audio", content=b"\x00\x00", headers=headers)

    assert clarification.status_code == 200
    assert clarification.json()["status"] == "answered"
    assert "5-minute session" in clarification.json()["answer"]
    assert started.status_code == 200
    assert started.json()["status"] == "action_completed"
    assert started.json()["answer"] == "I started a 5-minute study session for Database."
    session = mcp.get_open_study_session("student-1")
    assert session["duration_minutes"] == 5
    assert session["source"] == "device"
    mcp.cancel_study_session("student-1", session["id"])


def test_typed_chat_and_audio_use_the_same_strict_tool_catalog(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    payloads = []
    monkeypatch.setattr(
        main,
        "call_tool",
        lambda name, arguments, user_id=None, **kwargs: {
            "period": "week",
            "start_date": "2026-12-28",
            "end_date": "2026-12-29",
            "session_count": 2,
            "total_minutes": 37,
            "by_subject": [{"subject": "Math", "minutes": 37}],
        },
    )

    async def fake_completion(base_url, payload):
        payloads.append(payload)
        return {
            "message": {
                "tool_calls": [{
                    "function": {
                        "name": "get_study_stats",
                        "arguments": json.dumps({"period": "week"}),
                    },
                }],
            },
        }

    monkeypatch.setattr(main, "request_ai_completion", fake_completion)
    question = "Can you summarize my recorded study time from the previous week?"
    monkeypatch.setattr(main, "transcribe_pcm", lambda audio_bytes: question)

    typed = client.post("/chat", json={"text": question})
    audio = client.post("/audio", content=b"\x00\x00\x01\x00", headers={"Content-Type": "audio/pcm"})

    assert typed.status_code == 200
    assert audio.status_code == 200
    assert typed.json()["reply"] == "You studied 37 minutes across 2 completed sessions this week."
    assert audio.json()["answer"] == typed.json()["reply"]
    assert payloads[0]["tools"] == payloads[1]["tools"] == main.OPENAI_TOOL_DEFINITIONS
    assert all(
        set(message) == {"role", "content"}
        for payload in payloads
        for message in payload["messages"]
    )
    assert all(item["function"]["strict"] is True for item in payloads[0]["tools"])
    assert all(item["function"]["parameters"]["additionalProperties"] is False for item in payloads[0]["tools"])
    tool_names = {item["function"]["name"] for item in payloads[0]["tools"]}
    assert {
        "start_study_session",
        "pause_study_session",
        "resume_study_session",
        "stop_study_session",
    }.issubset(tool_names)


def test_tool_arguments_reject_unknown_fields_and_unknown_subjects(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="Unexpected get_study_stats argument"):
        mcp.call_tool("get_study_stats", {"period": "week", "user_id": "someone-else"}, "student-1")

    with pytest.raises(ValueError, match="not an existing active subject"):
        mcp.call_tool(
            "create_task",
            {"title": "homework", "subject": "Made Up Subject"},
            "student-1",
            strict_subject=True,
        )

    with pytest.raises(ValueError, match="Which existing subject"):
        mcp.call_tool(
            "create_task",
            {"title": "homework"},
            "student-1",
            strict_subject=True,
        )


def test_task_lookup_is_user_scoped_ambiguous_matches_ask_and_deletion_confirms(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    math = mcp.list_subjects("student-1")[0]
    first = mcp.create_task("Math homework", subject=math["name"], subject_id=math["id"], user_id="student-1")
    second = mcp.create_task("Math homework review", subject=math["name"], subject_id=math["id"], user_id="student-1")
    other_user_subject = mcp.list_subjects("student-2")[0]
    other_user_task = mcp.create_task(
        "Math homework",
        subject=other_user_subject["name"],
        subject_id=other_user_subject["id"],
        user_id="student-2",
    )

    with pytest.raises(mcp.AmbiguousTaskError):
        mcp.call_tool("complete_task", {"task_id": "homework"}, "student-1")
    assert all(task["status"] == "pending" for task in mcp.get_tasks("student-1"))
    assert mcp.get_tasks("student-2")[0]["id"] == other_user_task["id"]

    unique = mcp.create_task("Biology notes", subject=math["name"], subject_id=math["id"], user_id="student-1")
    first_request = main._handle_tool_call("delete_task", {"task_id": "Biology notes"}, "student-1", "web")
    assert first_request["status"] == "needs_confirmation"
    assert any(task["id"] == unique["id"] for task in mcp.get_tasks("student-1"))

    cancelled = main._confirmation_value("no")
    assert cancelled is False
    confirmed = main._handle_tool_call(
        "delete_task",
        {"task_id": unique["id"]},
        "student-1",
        "web",
        confirm_delete=True,
    )
    assert confirmed["status"] == "action_completed"
    assert all(task["id"] != unique["id"] for task in mcp.get_tasks("student-1"))


def test_chat_delete_task_asks_for_title_then_confirms_before_deleting(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    task = mcp.create_task("Biology notes", subject="Biology", user_id="student-1")

    clarification = client.post("/chat", json={"text": "delete a task"})
    assert clarification.status_code == 200
    assert clarification.json()["status"] == "ok"
    assert "Which task should I delete?" in clarification.json()["reply"]
    assert "saved items" not in clarification.json()["reply"]

    confirmation = client.post("/chat", json={"text": "Biology notes"})
    assert confirmation.status_code == 200
    assert confirmation.json()["reply"] == "Are you sure you want to delete Biology notes? Please say yes or no."
    assert any(item["id"] == task["id"] for item in mcp.get_tasks("student-1"))

    deleted = client.post("/chat", json={"text": "Yes, delete it."})
    assert deleted.status_code == 200
    assert deleted.json()["reply"] == "I deleted that task."
    assert all(item["id"] != task["id"] for item in mcp.get_tasks("student-1"))


def test_chat_saves_voice_notes_from_inline_text_or_follow_up(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    main.pending_voice_notes.discard("student-1")

    inline = client.post(
        "/chat",
        json={"text": "Save this as a voice note: Review binary trees tomorrow."},
    )
    assert inline.status_code == 200
    assert inline.json()["reply"] == "I saved that voice note. You can open Voice Notes in the web app."
    assert mcp.get_voice_notes("student-1")[0]["transcript"] == "Review binary trees tomorrow."

    prompt = client.post("/chat", json={"text": "save this as a voice note"})
    assert prompt.status_code == 200
    assert "What would you like me to save" in prompt.json()["reply"]

    follow_up = client.post("/chat", json={"text": "Remember to review recursion before the exam."})
    assert follow_up.status_code == 200
    assert mcp.get_voice_notes("student-1")[0]["transcript"] == "Remember to review recursion before the exam."


def test_chat_reads_saved_top_priority_task_and_progress(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    math = next(item for item in mcp.list_subjects("student-1") if item["name"] == "Math")
    mcp.create_task(
        "Math worksheet",
        subject=math["name"],
        subject_id=math["id"],
        due_date=mcp.manila_today().isoformat(),
        priority="medium",
        user_id="student-1",
    )
    mcp.create_task(
        "Biology exam review",
        subject="Biology",
        due_date=(mcp.manila_today() + timedelta(days=5)).isoformat(),
        priority="high",
        user_id="student-1",
    )
    mcp._award_xp_event("student-1", "legacy", "overview-xp", 500)
    mcp._save_gamification_state(
        "student-1",
        {
            "streak": 3,
            "last_study_date": mcp.manila_today().isoformat(),
            "achievements": mcp._default_gamification_state()["achievements"],
            "quests": [],
        },
    )

    priority = client.post("/chat", json={"text": "what should I work on first?"})
    assert priority.status_code == 200
    assert "Biology exam review" in priority.json()["reply"]
    assert "high priority" in priority.json()["reply"]

    overview = client.post("/chat", json={"text": "what is my level"})
    assert overview.status_code == 200
    assert "Level 3" in overview.json()["reply"]
    assert "500 XP" in overview.json()["reply"]
    assert "3-day study streak" in overview.json()["reply"]


def test_chat_filters_tasks_by_subject_date_overdue_priority_and_status(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    today = mcp.manila_today()
    tomorrow = today + timedelta(days=1)
    math = next(item for item in mcp.list_subjects("student-1") if item["name"] == "Math")
    mcp.create_task(
        "Math worksheet",
        subject=math["name"],
        subject_id=math["id"],
        due_date=tomorrow.isoformat(),
        priority="high",
        user_id="student-1",
    )
    mcp.create_task(
        "Math practice",
        subject=math["name"],
        subject_id=math["id"],
        due_date=tomorrow.isoformat(),
        priority="medium",
        status="in_progress",
        user_id="student-1",
    )
    mcp.create_task(
        "Biology overdue review",
        subject="Biology",
        due_date=(today - timedelta(days=1)).isoformat(),
        priority="high",
        user_id="student-1",
    )
    mcp.create_task(
        "Completed Math notes",
        subject=math["name"],
        subject_id=math["id"],
        due_date=tomorrow.isoformat(),
        priority="low",
        status="completed",
        user_id="student-1",
    )

    queries = (
        (
            "What are my tasks for Math?",
            ("Math worksheet", "Math practice", "Completed Math notes"),
            ("high priority", "in progress", "completed"),
        ),
        (
            f"What are my tasks for {tomorrow.strftime('%B %d')}?",
            ("Math worksheet", "Math practice", "Completed Math notes"),
            (f"due {tomorrow.strftime('%B')} {tomorrow.day}",),
        ),
        (
            "List my high priority tasks for Math due tomorrow.",
            ("Math worksheet",),
            ("high priority", f"due {tomorrow.strftime('%B')} {tomorrow.day}"),
        ),
        ("Show my overdue tasks.", ("Biology overdue review",), ("high priority", "to do")),
        ("List my high priority tasks.", ("Math worksheet", "Biology overdue review"), ("high priority",)),
        ("List my medium priority tasks.", ("Math practice",), ("medium priority",)),
        ("Show my to-do tasks.", ("Math worksheet", "Biology overdue review"), ("to do",)),
        ("List my in progress tasks.", ("Math practice",), ("in progress",)),
        ("Show my completed tasks.", ("Completed Math notes",), ("completed",)),
    )
    for text, expected_titles, expected_details in queries:
        response = client.post("/chat", json={"text": text})
        assert response.status_code == 200
        reply = response.json()["reply"]
        for title in expected_titles:
            assert title in reply, (text, reply)
        for detail in expected_details:
            assert detail in reply, (text, reply)
        unexpected_titles = {
            "Math worksheet",
            "Math practice",
            "Biology overdue review",
            "Completed Math notes",
        } - set(expected_titles)
        for title in unexpected_titles:
            assert title not in reply, (text, reply)


def test_task_search_requires_a_user_scope_for_supabase(monkeypatch):
    monkeypatch.setattr(mcp, "use_supabase", lambda: True)

    with pytest.raises(ValueError, match="Sign in to search your saved tasks"):
        mcp.search_tasks()


def test_study_stats_use_saved_manila_week_data(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    clock = [datetime(2026, 12, 29, 1, 0, tzinfo=timezone.utc)]
    monkeypatch.setattr(mcp, "utc_now", lambda: clock[0])
    monkeypatch.setattr(
        mcp,
        "manila_today",
        lambda instant=None: (instant or clock[0]).astimezone(mcp.MANILA).date(),
    )
    subject = mcp.list_subjects("student-1")[0]
    session = mcp.start_study_session("student-1", subject["id"], duration_minutes=25)
    clock[0] += timedelta(minutes=25)
    mcp.stop_study_session("student-1", session["id"])

    stats = mcp.get_study_stats("student-1", "week")

    assert stats["total_minutes"] == sum(
        int(item["minutes"] or 0)
        for item in mcp.list_study_sessions("student-1")
        if mcp.manila_today(mcp._parse_timestamp(item["ended_at"])) == mcp.manila_today()
    )
    assert stats["session_count"] == 1


def test_assistant_can_pause_and_resume_web_started_timer_from_device_source(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    now = [datetime(2026, 12, 29, 1, 0, tzinfo=timezone.utc)]
    monkeypatch.setattr(mcp, "utc_now", lambda: now[0])
    subject = mcp.list_subjects("student-1")[0]
    started = mcp.call_tool(
        "start_study_session",
        {"subject": subject["name"]},
        "student-1",
    )

    now[0] += timedelta(minutes=5)
    paused = mcp.call_tool("pause_study_session", {}, "student-1", source="device")
    assert paused["paused_at"] == now[0].isoformat()
    now[0] += timedelta(minutes=10)
    assert mcp.study_session_remaining_seconds(paused, now[0]) == 20 * 60

    resumed = mcp.call_tool("resume_study_session", {}, "student-1", source="device")
    assert resumed["paused_at"] is None
    assert resumed["paused_seconds"] == 10 * 60
    now[0] += timedelta(minutes=15)
    stopped = mcp.call_tool("stop_study_session", {}, "student-1", source="device")

    assert stopped["id"] == started["id"]
    assert stopped["minutes"] == 20


def test_progress_weekly_study_time_uses_chat_stats_result(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    monkeypatch.setattr(
        main,
        "get_study_stats",
        lambda user_id, period: {
            "total_minutes": 35,
            "session_count": 2,
            "period": period,
        },
    )

    response = client.get("/progress")

    assert response.status_code == 200
    assert response.json()["progress"]["weeklyStudyMinutes"] == 35
