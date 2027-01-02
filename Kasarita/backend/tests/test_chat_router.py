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
    mcp.create_subject("student-1", "Math")
    main.pending_reminder_actions.pop("student-1", None)
    main.pending_task_deletions.pop("student-1", None)
    main.pending_task_completions.pop("student-1", None)
    main.pending_item_type_choices.pop("student-1", None)
    main.pending_study_sessions.pop("student-1", None)
    main.pending_voice_notes.discard("student-1")
    main.pending_analytics_questions.discard("student-1")
    main.last_list_context.pop("student-1", None)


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
    mcp.create_subject("student-1", "Database")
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


def test_chat_distinguishes_pomodoro_cycles_from_a_regular_25_minute_session(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)

    pomodoro_response = client.post(
        "/chat",
        json={"text": "start a Pomodoro session with Math"},
    )
    assert pomodoro_response.status_code == 200
    pomodoro_session = mcp.get_open_study_session("student-1")
    assert pomodoro_session["duration_minutes"] == 25
    assert bool(pomodoro_session["pomodoro"]) is True
    mcp.cancel_study_session("student-1", pomodoro_session["id"])

    regular_response = client.post(
        "/chat",
        json={"text": "start a 25-minute study session with Math"},
    )
    assert regular_response.status_code == 200
    regular_session = mcp.get_open_study_session("student-1")
    assert regular_session["duration_minutes"] == 25
    assert bool(regular_session["pomodoro"]) is False
    mcp.cancel_study_session("student-1", regular_session["id"])


def test_chat_answers_current_pomodoro_sequence_count(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)

    response = client.post(
        "/chat",
        json={
            "text": "How many Pomodoro sessions did I set?",
            "pomodoro_context": {
                "count": 4,
                "current_index": 1,
                "phase": "focus",
            },
        },
    )

    assert response.status_code == 200
    assert response.json()["reply"] == (
        "Your current Pomodoro sequence has 4 sessions total. "
        "You are on focus 2 of 4."
    )


def test_chat_requests_subject_and_keeps_custom_duration(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    mcp.create_subject("student-1", "Database")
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


def test_audio_study_timer_commands_are_disabled_on_device(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    main.pending_study_sessions.pop("student-1", None)
    monkeypatch.setenv("KASARITA_DEVICE_TOKEN", "test-device-token")
    monkeypatch.setattr(main, "transcribe_pcm", lambda audio_bytes, *args: "start a 5 minute study session")
    headers = {
        "Content-Type": "audio/pcm",
        "X-Device-Id": "esp32-s3",
        "X-Device-Token": "test-device-token",
    }

    response = client.post("/audio", content=b"\x00\x00", headers=headers)

    assert response.status_code == 200
    assert response.json()["status"] == "answered"
    assert response.json()["answer"] == "Study timer controls are available in the web app."
    assert mcp.get_open_study_session("student-1") is None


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
    monkeypatch.setattr(main, "transcribe_pcm", lambda audio_bytes, *args: question)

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
    mcp.create_subject("student-2", "Math")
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
    assert "XP" not in overview.json()["reply"]
    assert "streak" not in overview.json()["reply"]

    xp = client.post("/chat", json={"text": "how much XP do I have"})
    assert xp.status_code == 200
    assert "500 XP" in xp.json()["reply"]
    assert "streak" not in xp.json()["reply"]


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
            ("Math worksheet", "Math practice"),
            ("in progress",),
        ),
        (
            f"What are my tasks for {tomorrow.strftime('%B %d')}?",
            ("Math worksheet", "Math practice"),
            ("in progress",),
        ),
        (
            "List my high priority tasks for Math due tomorrow.",
            ("Math worksheet",),
            ("high priority",),
        ),
        ("Show my overdue tasks.", ("Biology overdue review",), ("overdue",)),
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


def test_task_search_filters_notes_and_date_range_then_sorts_and_limits(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    today = mcp.manila_today()
    math = next(item for item in mcp.list_subjects("student-1") if item["name"] == "Math")
    mcp.create_task(
        "Review recursion",
        subject=math["name"],
        subject_id=math["id"],
        notes="Study binary trees",
        due_date=(today + timedelta(days=2)).isoformat(),
        priority="low",
        user_id="student-1",
    )
    mcp.create_task(
        "Finish worksheet",
        subject=math["name"],
        subject_id=math["id"],
        notes="Practice recursion problems",
        due_date=(today + timedelta(days=1)).isoformat(),
        priority="high",
        user_id="student-1",
    )
    mcp.create_task(
        "Other subject task",
        subject="Biology",
        due_date=(today + timedelta(days=1)).isoformat(),
        notes="No matching content",
        user_id="student-1",
    )

    results = mcp.search_tasks(
        "student-1",
        query="recursion",
        due_date_from=today.isoformat(),
        due_date_to=(today + timedelta(days=3)).isoformat(),
        sort_by="due_date",
        sort_order="asc",
        limit=1,
    )

    assert [task["title"] for task in results] == ["Finish worksheet"]
    priority_results = mcp.search_tasks(
        "student-1",
        query="recursion",
        sort_by="priority",
        sort_order="asc",
        limit=5,
    )
    assert [task["title"] for task in priority_results] == ["Finish worksheet", "Review recursion"]


def test_reminder_search_filters_status_and_date_and_formats_manila_time(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    today = mcp.manila_today()
    tomorrow = today + timedelta(days=1)
    first = mcp.create_reminder("Call dentist", tomorrow.isoformat(), "student-1")
    second = mcp.create_reminder("Submit form", (tomorrow + timedelta(days=1)).isoformat(), "student-1")
    mcp.complete_reminder(second["id"], "student-1")

    results = mcp.search_reminders(
        user_id="student-1",
        date_from=tomorrow.isoformat(),
        date_to=tomorrow.isoformat(),
        status="pending",
        sort_by="remind_at",
        sort_order="asc",
        limit=5,
    )

    assert [item["id"] for item in results] == [first["id"]]
    assert mcp.resolve_reminder_candidates("tomorrow", "student-1", pending_only=True)[0]["id"] == first["id"]
    assert mcp.format_calendar_datetime("2027-01-01T00:15:00+00:00").endswith("at 8:15 AM")


def test_voice_note_search_filters_text_and_local_date(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    mcp.save_voice_note("student-1", "Review binary trees.")
    mcp.save_voice_note("student-1", "Read the biology chapter.")

    results = mcp.list_voice_notes_tool(
        user_id="student-1",
        query="binary",
        date_from=mcp.manila_today().isoformat(),
        date_to=mcp.manila_today().isoformat(),
    )

    assert [item["transcript"] for item in results] == ["Review binary trees."]

    response = client.post("/chat", json={"text": "find voice notes about binary"})
    assert response.status_code == 200
    assert "Review binary trees" in response.json()["reply"]
    assert "biology chapter" not in response.json()["reply"]


def test_task_stats_are_scoped_and_progress_summary_returns_only_requested_metric(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    today = mcp.manila_today()
    mcp.create_task("Pending Math", subject="Math", due_date=today.isoformat(), user_id="student-1")
    mcp.create_task("Finished Math", subject="Math", status="completed", user_id="student-1")
    mcp.create_task("Biology task", subject="Biology", user_id="student-1")
    mcp._award_xp_event("student-1", "legacy", "scoped-xp", 500)
    mcp._save_gamification_state(
        "student-1",
        {
            "streak": 3,
            "last_study_date": today.isoformat(),
            "achievements": mcp._default_gamification_state()["achievements"],
            "quests": [],
        },
    )

    stats = mcp.get_task_stats("student-1", period="all_time", subject="Math")
    level = mcp.get_progress_summary("student-1", scope="level")

    assert stats == {
        "period": "all_time",
        "subject": "Math",
        "total": 2,
        "completed": 1,
        "active": 1,
        "overdue": 0,
    }
    assert level == {"scope": "level", "level": 3}


def test_reminder_chat_can_filter_complete_and_confirm_delete(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    tomorrow = mcp.manila_today() + timedelta(days=1)
    target = mcp.create_reminder("Water plants", tomorrow.isoformat(), "student-1")
    other = mcp.create_reminder("Call dentist", (tomorrow + timedelta(days=1)).isoformat(), "student-1")

    listing = client.post("/chat", json={"text": "show my reminders tomorrow"})
    assert listing.status_code == 200
    assert "Water plants" in listing.json()["reply"]
    assert "Call dentist" not in listing.json()["reply"]
    assert "+00:00" not in listing.json()["reply"]

    completed = client.post("/chat", json={"text": "mark reminder Water plants as done"})
    assert completed.status_code == 200
    assert completed.json()["reply"] == "I marked Water plants as done."
    assert next(item for item in mcp.get_schedule("student-1") if item["id"] == target["id"])["status"] == "completed"

    confirmation = client.post("/chat", json={"text": "delete reminder Call dentist"})
    assert confirmation.status_code == 200
    assert "Are you sure" in confirmation.json()["reply"]
    assert any(item["id"] == other["id"] for item in mcp.get_schedule("student-1"))

    deleted = client.post("/chat", json={"text": "yes"})
    assert deleted.status_code == 200
    assert all(item["id"] != other["id"] for item in mcp.get_schedule("student-1"))


def test_ambiguous_reminder_action_asks_which_one(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    mcp.create_reminder("Submit lab report", user_id="student-1")
    mcp.create_reminder("Submit biology report", user_id="student-1")
    other_user_reminder = mcp.create_reminder("Submit other report", user_id="student-2")

    response = client.post("/chat", json={"text": "mark reminder report done"})

    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert "Which one do you mean" in response.json()["reply"]
    reminders = mcp.get_schedule("student-1")
    assert all(item["status"] == "pending" for item in reminders)

    selected = client.post("/chat", json={"text": "the first one"})
    assert selected.status_code == 200
    assert selected.json()["reply"] == "I marked Submit lab report as done."
    reminders = mcp.get_schedule("student-1")
    assert reminders[0]["status"] == "completed"
    assert reminders[1]["status"] == "pending"
    assert mcp.get_schedule("student-2")[0]["id"] == other_user_reminder["id"]
    assert mcp.get_schedule("student-2")[0]["status"] == "pending"


def test_general_analytics_request_asks_for_a_specific_scope(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)

    response = client.post("/chat", json={"text": "show my analytics"})

    assert response.status_code == 200
    assert "study time, tasks, XP, streaks, or quests" in response.json()["reply"]


def test_task_lists_default_to_three_unfinished_items_and_continue(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    today = mcp.manila_today()
    tasks = [
        mcp.create_task(
            f"Task {index}",
            due_date=(today + timedelta(days=index)).isoformat(),
            user_id="student-1",
        )
        for index in range(1, 5)
    ]
    mcp.create_task("Completed task", status="completed", user_id="student-1")

    first_page = client.post("/chat", json={"text": "what are my tasks"})
    assert first_page.status_code == 200
    reply = first_page.json()["reply"]
    assert all(task["title"] in reply for task in tasks[:3])
    assert tasks[3]["title"] not in reply
    assert "Completed task" not in reply
    assert "one more" in reply

    second_page = client.post("/chat", json={"text": "give them to me"})
    assert second_page.status_code == 200
    assert tasks[3]["title"] in second_page.json()["reply"]
    assert "Completed task" not in second_page.json()["reply"]


def test_reminder_lists_hide_past_items_and_continue_in_three_item_pages(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    today = mcp.manila_today()
    mcp.create_reminder("Yesterday reminder", (today - timedelta(days=1)).isoformat(), "student-1")
    reminders = [
        mcp.create_reminder(
            f"Upcoming {index}",
            (today + timedelta(days=index)).isoformat(),
            "student-1",
        )
        for index in range(4)
    ]
    completed = mcp.create_reminder("Completed reminder", today.isoformat(), "student-1")
    mcp.complete_reminder(completed["id"], "student-1")

    first_page = client.post("/chat", json={"text": "what are my reminders"})
    assert first_page.status_code == 200
    reply = first_page.json()["reply"]
    assert all(item["title"] in reply for item in reminders[:3])
    assert reminders[3]["title"] not in reply
    assert "Yesterday reminder" not in reply
    assert "Completed reminder" not in reply
    assert "one more" in reply

    second_page = client.post("/chat", json={"text": "yes"})
    assert second_page.status_code == 200
    assert reminders[3]["title"] in second_page.json()["reply"]


def test_reminder_action_resolves_first_item_from_last_spoken_list(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    today = mcp.manila_today()
    first = mcp.create_reminder("Submit assignment", today.isoformat(), "student-1")
    mcp.create_reminder(
        "Prepare presentation",
        (today + timedelta(days=1)).isoformat(),
        "student-1",
    )

    listed = client.post("/chat", json={"text": "what are my reminders"})
    assert listed.status_code == 200
    assert "Submit assignment" in listed.json()["reply"]

    completed = client.post("/chat", json={"text": "mark the first one done"})

    assert completed.status_code == 200
    assert completed.json()["reply"] == "I marked Submit assignment as done."
    assert next(
        item for item in mcp.get_schedule("student-1")
        if item["id"] == first["id"]
    )["status"] == "completed"


def test_three_item_lists_do_not_offer_an_empty_next_page(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    today = mcp.manila_today()
    for index in range(3):
        mcp.create_reminder(
            f"Reminder {index}",
            (today + timedelta(days=index)).isoformat(),
            "student-1",
        )

    listed = client.post("/chat", json={"text": "what are my reminders"})

    assert listed.status_code == 200
    assert "hear them" not in listed.json()["reply"]
    continued = client.post("/chat", json={"text": "continue"})
    assert continued.status_code == 200
    assert continued.json()["reply"] == "That's everything I found."


def test_same_title_task_and_reminder_requires_type_choice(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    task = mcp.create_task("Submit application", user_id="student-1")
    reminder = mcp.create_reminder(
        "Submit application",
        (mcp.manila_today() + timedelta(days=1)).isoformat(),
        "student-1",
    )

    clarification = client.post(
        "/chat",
        json={"text": "mark Submit application as done"},
    )
    assert clarification.status_code == 200
    assert "task or the reminder" in clarification.json()["reply"]

    selected = client.post("/chat", json={"text": "reminder"})
    assert selected.status_code == 200
    assert selected.json()["reply"] == "I marked Submit application as done."
    assert next(item for item in mcp.get_tasks("student-1") if item["id"] == task["id"])["status"] == "pending"
    assert next(item for item in mcp.get_schedule("student-1") if item["id"] == reminder["id"])["status"] == "completed"


def test_unqualified_completion_can_mark_a_unique_reminder_done(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    reminder = mcp.create_reminder(
        "Attend conference",
        (mcp.manila_today() + timedelta(days=1)).isoformat(),
        "student-1",
    )

    response = client.post(
        "/chat",
        json={"text": "I'm done with Attend conference"},
    )

    assert response.status_code == 200
    assert response.json()["reply"] == "I marked Attend conference as done."
    assert next(item for item in mcp.get_schedule("student-1") if item["id"] == reminder["id"])["status"] == "completed"


def test_new_timer_request_clears_pending_reminder_target(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    main.pending_reminder_actions["student-1"] = {
        "mode": "target",
        "action": "complete_reminder",
    }

    response = client.post("/chat", json={"text": "start a 25 minute timer"})

    assert response.status_code == 200
    assert "Which subject" in response.json()["reply"]
    assert "reminder" not in response.json()["reply"].casefold()
    assert "student-1" not in main.pending_reminder_actions
    assert main.pending_study_sessions["student-1"]["duration_minutes"] == 25


def test_unmatched_reminder_followup_does_not_reopen_target_prompt(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    main.pending_reminder_actions["student-1"] = {
        "mode": "target",
        "action": "complete_reminder",
    }

    response = client.post("/chat", json={"text": "qwerty not a reminder title"})

    assert response.status_code == 200
    assert "manage reminders in the web app" in response.json()["reply"]
    assert "student-1" not in main.pending_reminder_actions


def test_unsupported_request_points_to_web_app_without_ai_unavailable_message(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)

    response = client.post("/chat", json={"text": "do something unsupported"})

    assert response.status_code == 200
    assert "use the Kasarita web app" in response.json()["reply"]
    assert "AI assistant is unavailable" not in response.json()["reply"]


def test_date_filtered_task_and_reminder_lists_do_not_repeat_the_date(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    tomorrow = mcp.manila_today() + timedelta(days=1)
    mcp.create_task("Finish outline", due_date=tomorrow.isoformat(), user_id="student-1")
    mcp.create_reminder("Attend meeting", tomorrow.isoformat(), "student-1")

    task_reply = client.post("/chat", json={"text": "what are my tasks tomorrow"}).json()["reply"]
    reminder_reply = client.post("/chat", json={"text": "what are my reminders tomorrow"}).json()["reply"]

    assert "Finish outline" in task_reply
    assert "tomorrow" not in task_reply.casefold()
    assert "Attend meeting" in reminder_reply
    assert "tomorrow" not in reminder_reply.casefold()


def test_natural_task_completion_and_finished_task_listing(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    target = mcp.create_task("Study mathematics", user_id="student-1")
    finished = [
        mcp.create_task(f"Finished {index}", status="completed", user_id="student-1")
        for index in range(4)
    ]

    completed = client.post("/chat", json={"text": "mark study mathematics as done"})
    assert completed.status_code == 200
    assert completed.json()["reply"] == "I marked Study mathematics as done."
    assert next(item for item in mcp.get_tasks("student-1") if item["id"] == target["id"])["status"] == "completed"

    second_target = mcp.create_task("Read networking notes", user_id="student-1")
    natural_completion = client.post(
        "/chat",
        json={"text": "I'm done with Read networking notes"},
    )
    assert natural_completion.status_code == 200
    assert "Read networking notes as done" in natural_completion.json()["reply"]
    assert next(
        item for item in mcp.get_tasks("student-1")
        if item["id"] == second_target["id"]
    )["status"] == "completed"

    listed = client.post("/chat", json={"text": "what are my finished tasks"})
    assert listed.status_code == 200
    assert all(item["title"] in listed.json()["reply"] for item in finished[:3])
    assert finished[3]["title"] not in listed.json()["reply"]
    assert "tasks in total" not in listed.json()["reply"]


def test_task_and_reminder_completion_bypass_timer_tool_selection(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    task = mcp.create_task("Lab report", user_id="student-1")
    reminder = mcp.create_reminder("Pay tuition", user_id="student-1")
    subject = mcp.list_subjects("student-1")[0]
    session = mcp.start_study_session("student-1", subject["id"], duration_minutes=25)
    ai_calls = []

    async def misrouted_timer_completion(base_url, payload):
        ai_calls.append(payload)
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

    monkeypatch.setattr(main, "request_ai_completion", misrouted_timer_completion)

    task_response = client.post("/chat", json={"text": "done with task Lab report"})
    reminder_response = client.post("/chat", json={"text": "I'm finished with reminder Pay tuition"})

    assert task_response.status_code == 200
    assert "Lab report as done" in task_response.json()["reply"]
    assert reminder_response.status_code == 200
    assert "Pay tuition as done" in reminder_response.json()["reply"]
    assert next(item for item in mcp.get_tasks("student-1") if item["id"] == task["id"])["status"] == "completed"
    assert next(item for item in mcp.get_schedule("student-1") if item["id"] == reminder["id"])["status"] == "completed"
    assert mcp.get_open_study_session("student-1")["id"] == session["id"]
    assert ai_calls == []


def test_task_creation_extracts_subject_suffix(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)

    response = client.post(
        "/chat",
        json={"text": "create task study machine learning due tomorrow under math"},
    )

    assert response.status_code == 200
    assert "Which existing subject" not in response.json()["reply"]
    task = mcp.get_tasks("student-1")[0]
    assert task["title"] == "Study machine learning"
    assert task["subject"] == "Math"
    assert task["due_date"] == (mcp.manila_today() + timedelta(days=1)).isoformat()


def test_task_creation_extracts_subject_priority_and_named_title(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    mcp.create_subject("student-1", "Intermediate Programming")

    first = client.post(
        "/chat",
        json={
            "text": (
                "add task under intermediate programming due on sunday with low priority. "
                "the name of the task is study recursion"
            )
        },
    )
    second = client.post(
        "/chat",
        json={
            "text": (
                "add task study recursion due on January 4 under the subject "
                "intermediate programming with high priority"
            )
        },
    )

    assert first.status_code == 200
    assert second.status_code == 200
    assert "existing subject" not in first.json()["reply"].casefold()
    assert "existing subject" not in second.json()["reply"].casefold()
    tasks = mcp.get_tasks("student-1")
    low_priority = next(task for task in tasks if task["priority"] == "low")
    high_priority = next(task for task in tasks if task["priority"] == "high")
    assert low_priority["title"] == "Study recursion"
    assert low_priority["subject"] == "Intermediate Programming"
    assert low_priority["due_date"] == mcp.resolve_calendar_date("sunday")
    assert high_priority["title"] == "Study recursion"
    assert high_priority["subject"] == "Intermediate Programming"
    assert high_priority["due_date"] == mcp.resolve_calendar_date("January 4")


def test_completed_task_and_reminder_lists_only_speak_titles_and_accept_yes(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    today = mcp.manila_today()
    for index in range(4):
        mcp.create_task(
            f"Completed task {index}",
            due_date=(today + timedelta(days=index)).isoformat(),
            status="completed",
            user_id="student-1",
        )

    tasks = client.post("/chat", json={"text": "what are my completed tasks"})
    assert tasks.status_code == 200
    assert all(f"Completed task {index}" in tasks.json()["reply"] for index in range(3))
    assert ", completed" not in tasks.json()["reply"]
    assert "due " not in tasks.json()["reply"]
    task_page_two = client.post("/chat", json={"text": "yes"})
    assert task_page_two.status_code == 200
    assert "Completed task 3" in task_page_two.json()["reply"]
    assert "use the Kasarita web app" not in task_page_two.json()["reply"]

    reminders = []
    for index in range(4):
        reminder = mcp.create_reminder(
            f"Completed reminder {index}",
            (today + timedelta(days=index)).isoformat(),
            "student-1",
        )
        reminders.append(reminder)
        mcp.complete_reminder(reminder["id"], "student-1")

    listed = client.post("/chat", json={"text": "what are my done reminders"})
    assert listed.status_code == 200
    assert all(item["title"] in listed.json()["reply"] for item in reminders[:3])
    assert "today" not in listed.json()["reply"].casefold()
    assert "tomorrow" not in listed.json()["reply"].casefold()
    reminder_page_two = client.post("/chat", json={"text": "yes"})
    assert reminder_page_two.status_code == 200
    assert reminders[3]["title"] in reminder_page_two.json()["reply"]
    assert "use the Kasarita web app" not in reminder_page_two.json()["reply"]


def test_analytics_followup_all_and_multiple_scopes(tmp_path, monkeypatch):
    configure_local_database(tmp_path, monkeypatch)
    mcp._award_xp_event("student-1", "legacy", "combined-analytics", 250)
    mcp._save_gamification_state(
        "student-1",
        {
            "streak": 2,
            "last_study_date": mcp.manila_today().isoformat(),
            "achievements": mcp._default_gamification_state()["achievements"],
            "quests": [
                {"id": "q-test", "title": "Finish a lesson", "progress": 1, "target": 2},
            ],
        },
    )

    clarification = client.post("/chat", json={"text": "what are my stats"})
    assert clarification.status_code == 200
    assert "Which would you like to review" in clarification.json()["reply"]

    all_stats = client.post("/chat", json={"text": "all"})
    assert all_stats.status_code == 200
    assert "studied" in all_stats.json()["reply"]
    assert "tasks" in all_stats.json()["reply"]
    assert "XP" in all_stats.json()["reply"]
    assert "streak" in all_stats.json()["reply"]
    assert "quest" in all_stats.json()["reply"]

    multiple = client.post("/chat", json={"text": "streak and quests"})
    assert multiple.status_code == 200
    assert "streak" in multiple.json()["reply"]
    assert "current quests are" in multiple.json()["reply"]
    assert "Complete 2 tasks today" in multiple.json()["reply"]
    assert "XP" not in multiple.json()["reply"]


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
