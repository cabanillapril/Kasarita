import json
import sqlite3
import sys

from fastapi.testclient import TestClient
from types import ModuleType, SimpleNamespace
import pytest
from starlette.websockets import WebSocketDisconnect

from app.main import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def disable_external_ai_by_default(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)


def test_transcription_model_defaults_to_small_en(monkeypatch):
    from app import main

    model_args = {}
    whisper_module = ModuleType("faster_whisper")

    def fake_whisper_model(name, **kwargs):
        model_args["name"] = name
        model_args["kwargs"] = kwargs
        return object()

    whisper_module.WhisperModel = fake_whisper_model
    monkeypatch.setitem(sys.modules, "faster_whisper", whisper_module)
    monkeypatch.delenv("WHISPER_MODEL", raising=False)
    main.get_transcription_model.cache_clear()

    try:
        main.get_transcription_model()
    finally:
        main.get_transcription_model.cache_clear()

    assert model_args == {
        "name": "small.en",
        "kwargs": {"device": "cpu", "compute_type": "int8"},
    }


def test_health_endpoint():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}

def test_tts_endpoint_returns_16khz_pcm_and_logs_only_request_timings(monkeypatch, caplog):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_REQUIRE_AUTH", "true")
    caplog.set_level("INFO", logger="uvicorn.error")
    audio = b"\x01\x00\x02\x00\x03\x00\x04\x00"
    chunk = SimpleNamespace(
        audio_int16_bytes=audio,
        sample_rate=16000,
        sample_width=2,
        sample_channels=1,
    )
    voice = SimpleNamespace(synthesize=lambda text, syn_config=None: iter([chunk]))
    monkeypatch.setattr("app.main.get_piper_voice", lambda voice_name=None: voice)
    monkeypatch.setattr(
        "app.main.get_audio_settings",
        lambda user_id: {
            "speaker_volume": 100,
            "tts_voice": "en_US-hfc_female-medium.onnx",
        },
    )

    response = client.post(
        "/tts",
        json={"text": "Hello Kasarita"},
        headers={"X-Device-Id": "esp32-s3", "X-Request-Id": "tts-test-1"},
    )

    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/pcm"
    assert response.headers["x-audio-sample-rate"] == "16000"
    assert response.content == audio
    assert "voice_request id=tts-test-1" in caplog.text
    assert "stt_ms=0 ai_ms=0 tts_ms=" in caplog.text
    assert "Hello Kasarita" not in caplog.text


def test_audio_settings_save_and_validate_volume(tmp_path, monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "audio-settings.db"))

    saved = client.put("/settings/audio", json={"speaker_volume": 35})
    loaded = client.get("/settings/audio")
    invalid = client.put("/settings/audio", json={"speaker_volume": 101})
    invalid_rate = client.put("/settings/audio", json={"tts_rate": "extreme"})

    assert saved.status_code == 200
    assert saved.json() == {"speaker_volume": 35}
    assert loaded.status_code == 200
    assert loaded.json()["speaker_volume"] == 35
    assert loaded.json()["tts_voice"] == "en_US-hfc_female-medium.onnx"
    assert loaded.json()["tts_rate"] == "normal"
    assert any(voice["id"] == "en_US-hfc_female-medium.onnx" for voice in loaded.json()["tts_voices"])
    assert invalid.status_code == 422
    assert invalid_rate.status_code == 422


def test_existing_sqlite_audio_preferences_get_new_defaults(tmp_path, monkeypatch):
    database = tmp_path / "old-preferences.db"
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(database))
    with sqlite3.connect(database) as connection:
        connection.execute(
            """
            CREATE TABLE user_preferences (
                user_id TEXT PRIMARY KEY,
                speaker_volume INTEGER NOT NULL DEFAULT 100,
                updated_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            "INSERT INTO user_preferences (user_id, speaker_volume, updated_at) VALUES (?, ?, ?)",
            ("existing-user", 42, "2024-01-01T00:00:00Z"),
        )

    from app.mcp import get_audio_settings

    settings = get_audio_settings("existing-user")

    assert settings == {
        "speaker_volume": 42,
        "tts_voice": "en_US-hfc_female-medium.onnx",
        "tts_rate": "normal",
    }


def test_audio_settings_include_and_save_azure_voices(tmp_path, monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "voice-provider.db"))
    monkeypatch.setenv("AZURE_SPEECH_KEY", "test-key")
    monkeypatch.setenv("AZURE_SPEECH_REGION", "eastus")

    voice_response = client.put(
        "/settings/audio",
        json={"tts_voice": "azure:en-US-GuyNeural"},
    )
    rate_response = client.put("/settings/audio", json={"tts_rate": "slow"})
    loaded = client.get("/settings/audio")

    assert voice_response.status_code == 200
    assert voice_response.json() == {"tts_voice": "azure:en-US-GuyNeural"}
    assert rate_response.status_code == 200
    assert rate_response.json() == {"tts_rate": "slow"}
    assert loaded.json()["tts_voice"] == "azure:en-US-GuyNeural"
    assert loaded.json()["tts_rate"] == "slow"
    azure_voice = next(
        voice for voice in loaded.json()["tts_voices"]
        if voice["id"] == "azure:en-US-GuyNeural"
    )
    assert azure_voice["label"] == "Azure Guy (online)"
    assert azure_voice["available"] is True


def test_legacy_supabase_audio_settings_default_rate_until_schema_migration(monkeypatch):
    import pytest
    import app.mcp as mcp

    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_KEY", "test-key")

    def fake_supabase_request(method, table, **kwargs):
        if kwargs["params"]["select"] == "speaker_volume,tts_voice,tts_rate":
            raise ValueError("column user_preferences.tts_rate does not exist")
        return [{"speaker_volume": 30, "tts_voice": "azure:en-US-GuyNeural"}]

    monkeypatch.setattr(mcp, "supabase_request", fake_supabase_request)

    assert mcp.get_audio_settings("existing-user") == {
        "speaker_volume": 30,
        "tts_voice": "azure:en-US-GuyNeural",
        "tts_rate": "normal",
    }
    with pytest.raises(ValueError, match="Apply backend/supabase_schema.sql"):
        mcp.save_audio_settings("existing-user", {"tts_rate": "slow"})


def test_tts_uses_azure_online_voice(monkeypatch):
    import app.main as main

    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("AZURE_SPEECH_KEY", "test-key")
    monkeypatch.setenv("AZURE_SPEECH_REGION", "eastus")
    monkeypatch.setattr(
        main,
        "get_audio_settings",
        lambda user_id: {
            "speaker_volume": 100,
            "tts_voice": "azure:en-US-AriaNeural",
            "tts_rate": "fast",
        },
    )
    request_data = {}

    class FakeResponse:
        content = b"\x01\x00\x02\x00"

        def raise_for_status(self):
            pass

    def fake_post(url, **kwargs):
        request_data["url"] = url
        request_data.update(kwargs)
        return FakeResponse()

    monkeypatch.setattr(main.httpx, "post", fake_post)
    response = client.post("/tts", json={"text": "Hello & welcome"})

    assert response.status_code == 200
    assert response.content == FakeResponse.content
    assert request_data["url"] == "https://eastus.tts.speech.microsoft.com/cognitiveservices/v1"
    assert request_data["headers"]["Ocp-Apim-Subscription-Key"] == "test-key"
    assert request_data["headers"]["X-Microsoft-OutputFormat"] == "raw-16khz-16bit-mono-pcm"
    assert "name='en-US-AriaNeural'" in request_data["content"].decode("utf-8")
    assert "<prosody rate='+20%'>Hello &amp; welcome</prosody>" in request_data["content"].decode("utf-8")
    assert "Hello &amp; welcome" in request_data["content"].decode("utf-8")


def test_tts_applies_saved_speaker_volume(monkeypatch):
    from array import array

    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_REQUIRE_AUTH", "false")
    audio = array("h", [10000, -10000, 32767, -32768]).tobytes()
    monkeypatch.setattr(
        "app.main.synthesize_speech_pcm",
        lambda text, voice_name, speech_rate: audio,
    )
    monkeypatch.setattr(
        "app.main.get_audio_settings",
        lambda user_id: {
            "speaker_volume": 50,
            "tts_voice": "en_US-hfc_female-medium.onnx",
        },
    )

    response = client.post("/tts", json={"text": "Hello Kasarita"})

    assert response.status_code == 200
    samples = array("h")
    samples.frombytes(response.content)
    assert samples.tolist() == [5000, -5000, 16384, -16384]


def test_tts_requires_authenticated_user_for_supabase_audio_settings(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_KEY", "test-key")
    monkeypatch.setenv("KASARITA_REQUIRE_AUTH", "false")
    monkeypatch.delenv("KASARITA_DEVICE_TOKEN", raising=False)

    response = client.post("/tts", json={"text": "Hello Kasarita"})

    assert response.status_code == 401
    assert "enrolled RFID card" in response.json()["detail"]


def test_tts_uses_saved_piper_voice(monkeypatch):
    used_voices = []
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setattr(
        "app.main.get_audio_settings",
        lambda user_id: {
            "speaker_volume": 100,
            "tts_voice": "en_US-amy-medium.onnx",
        },
    )

    def fake_synthesize(text, voice_name, speech_rate):
        used_voices.append(voice_name)
        return b"\x01\x00"

    monkeypatch.setattr("app.main.synthesize_speech_pcm", fake_synthesize)
    response = client.post("/tts", json={"text": "Hello Kasarita"})

    assert response.status_code == 200
    assert used_voices == ["en_US-amy-medium.onnx"]


def test_piper_speech_rate_controls_length_scale(monkeypatch):
    import app.main as main

    chunk = SimpleNamespace(
        audio_int16_bytes=b"\x01\x00\x02\x00",
        sample_rate=16000,
        sample_width=2,
        sample_channels=1,
    )
    observed_scales = []

    def synthesize(text, syn_config=None):
        observed_scales.append(
            None if syn_config is None else syn_config.length_scale
        )
        return iter([chunk])

    monkeypatch.setattr(
        main,
        "get_piper_voice",
        lambda voice_name=None: SimpleNamespace(synthesize=synthesize),
    )
    for rate in ("normal", "fast", "slow"):
        main.synthesize_speech_pcm("Hello", "voice.onnx", rate)

    assert observed_scales == [None, 0.85, 1.15]


def test_tts_uses_rfid_user_for_matching_device_token(monkeypatch):
    from array import array
    import app.main as main

    audio = array("h", [10000, -10000]).tobytes()
    monkeypatch.setenv("KASARITA_DEVICE_TOKEN", "test-device-token")
    monkeypatch.setattr(main, "active_device_user", {"id": "rfid-user", "email": None})
    requested_users = []

    def get_settings(user_id):
        requested_users.append(user_id)
        return {
            "speaker_volume": 20,
            "tts_voice": "en_US-hfc_female-medium.onnx",
        }

    monkeypatch.setattr(
        "app.main.synthesize_speech_pcm",
        lambda text, voice_name, speech_rate: audio,
    )
    monkeypatch.setattr("app.main.get_audio_settings", get_settings)
    response = client.post(
        "/tts",
        headers={"X-Device-Token": "test-device-token"},
        json={"text": "Hello Kasarita"},
    )

    assert response.status_code == 200
    assert requested_users == ["rfid-user"]
    samples = array("h")
    samples.frombytes(response.content)
    assert samples.tolist() == [2000, -2000]


def test_ai_completion_retries_when_answer_hits_token_limit(monkeypatch):
    import asyncio
    from app.main import ensure_terminal_punctuation, request_ai_completion

    monkeypatch.setenv("OPENAI_API_KEY", "test-api-key")
    token_limits = []

    class FakeResponse:
        def __init__(self, finish_reason, content):
            self.finish_reason = finish_reason
            self.content = content

        def raise_for_status(self):
            pass

        def json(self):
            return {
                "choices": [{
                    "finish_reason": self.finish_reason,
                    "message": {"content": self.content},
                }]
            }

    class FakeAsyncClient:
        def __init__(self, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc_value, traceback):
            pass

        async def post(self, url, headers, json):
            assert headers["Authorization"] == "Bearer test-api-key"
            assert "max_tokens" not in json
            token_limits.append(json["max_completion_tokens"])
            if len(token_limits) == 1:
                return FakeResponse("length", "This answer was cut")
            return FakeResponse("stop", "This answer was cut off and is now complete.")

    monkeypatch.setattr("app.main.httpx.AsyncClient", FakeAsyncClient)
    choice = asyncio.run(request_ai_completion("https://example.test/v1", {}))

    assert token_limits == [512, 768]
    assert choice["message"]["content"].endswith(".")
    assert ensure_terminal_punctuation("A complete thought") == "A complete thought."
    assert ensure_terminal_punctuation("Already complete!") == "Already complete!"


def test_tts_endpoint_reports_missing_voice_model(monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)

    def missing_voice(voice_name=None):
        from app.main import TTSNotConfiguredError
        raise TTSNotConfiguredError("Piper voice model is not configured.")

    monkeypatch.setattr("app.main.get_piper_voice", missing_voice)
    response = client.post("/tts", json={"text": "Hello"})

    assert response.status_code == 503
    assert response.json()["detail"] == "Piper voice model is not configured."


def test_chat_endpoint_returns_intent_and_reply(tmp_path, monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "chat-reminders.db"))
    response = client.post(
        "/chat",
        json={"text": "set a reminder for study on November 10, 2030", "device_id": "dev-1"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["intent"] == "command"
    assert payload["reply"] == "I created a reminder for study on November 10, 2030."


def test_http_web_chat_does_not_broadcast_response_twice(tmp_path, monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "web-chat-broadcast.db"))
    broadcasts = []

    async def record_broadcast(payload):
        broadcasts.append(payload)

    monkeypatch.setattr("app.main.manager.broadcast", record_broadcast)
    response = client.post("/chat", json={"text": "add Math task finish report"})

    assert response.json()["status"] == "ok"
    assert response.json()["intent"] == "command"
    assert broadcasts == []


def test_authenticated_chat_actions_appear_in_user_scoped_dashboard_endpoints(tmp_path, monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "authenticated-chat.db"))
    monkeypatch.setattr("app.main.current_user", lambda request: {"id": "student-1", "email": None})

    task_response = client.post("/chat", json={"text": "add Math task finish report"})
    assert task_response.json()["status"] == "ok"
    assert client.get("/tasks").json()["tasks"][0]["title"] == "Finish report"

    reminder_response = client.post(
        "/chat",
        json={"text": "set a reminder for study on November 10, 2030"},
    )
    assert reminder_response.json()["status"] == "ok"
    reminders = client.get("/reminders").json()["reminders"]
    assert len(reminders) == 1
    assert reminders[0]["title"] == "study"


def test_esp32_boot_chat_is_fast_backend_handshake(monkeypatch):
    async def unexpected_ai_call(*args, **kwargs):
        raise AssertionError("Startup handshake must not invoke AI.")

    monkeypatch.setattr("app.main._invoke_ai_tutor", unexpected_ai_call)

    response = client.post(
        "/chat",
        json={"text": "boot", "device_id": "esp32-s3"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "reply": "Backend connected.",
        "status": "ok",
        "intent": "health_check",
        "device_id": "esp32-s3",
    }


def test_websocket_chat_creates_reminder_visible_in_rest_endpoint(tmp_path, monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "websocket-reminders.db"))

    with client.websocket_connect("/ws") as websocket:
        websocket.send_json({"text": "set a reminder for study on November 10, 2030"})
        payload = websocket.receive_json()

    assert payload["status"] == "action_completed"
    assert payload["tool"] == "create_reminder"
    reminders = client.get("/reminders").json()["reminders"]
    assert len(reminders) == 1
    assert reminders[0]["title"] == "study"
    assert reminders[0]["remind_at"] == "2030-11-10"


def test_authenticated_voice_websocket_streams_sentence_audio_without_logging_content(
    monkeypatch,
    caplog,
):
    import app.main as main

    transcript = "How do I organize a long project?"
    answer = "Start by listing the milestones. Then break each one into small tasks."
    audio = b"\x01\x00" * 3000
    monkeypatch.setenv("KASARITA_DEVICE_TOKEN", "test-device-token")
    monkeypatch.setattr(main, "active_device_user", {"id": "voice-user", "email": None})
    monkeypatch.setattr(main, "transcribe_pcm", lambda _: transcript)
    monkeypatch.setattr(
        main,
        "get_audio_settings",
        lambda _: {
            "speaker_volume": 100,
            "tts_voice": "en_US-hfc_female-medium.onnx",
            "tts_rate": "normal",
        },
    )
    monkeypatch.setattr(main, "synthesize_speech_pcm", lambda *_: audio)

    async def route_message(
        text,
        user_id,
        session_id,
        source,
        on_ai_text=None,
        timings=None,
    ):
        assert text == transcript
        assert user_id == "voice-user"
        assert source == "device"
        await on_ai_text("Start by listing the milestones. ")
        await on_ai_text("Then break each one into small tasks.")
        timings["ai_ms"] = 25
        return {"status": "answered", "answer": answer}

    monkeypatch.setattr(main, "route_conversation_message", route_message)
    caplog.set_level("INFO", logger="uvicorn.error")
    events = []
    audio_chunks = []

    with client.websocket_connect(
        "/ws/voice",
        headers={"X-Device-Token": "test-device-token"},
    ) as websocket:
        websocket.send_json({
            "type": "start",
            "request_id": "voice-test-1",
        })
        websocket.send_bytes(b"\x00\x00\x01\x00")
        websocket.send_json({"type": "audio_end"})
        while True:
            message = websocket.receive()
            if message.get("bytes") is not None:
                audio_chunks.append(message["bytes"])
                continue
            event = json.loads(message["text"])
            events.append(event)
            if event["type"] == "complete":
                break

    assert [event["type"] for event in events] == [
        "request_started",
        "tts_start",
        "sentence_start",
        "sentence_end",
        "sentence_start",
        "sentence_end",
        "tts_end",
        "complete",
    ]
    assert [event["text"] for event in events if event["type"] == "sentence_start"] == [
        "Start by listing the milestones.",
        "Then break each one into small tasks.",
    ]
    assert len(audio_chunks) == 4
    assert all(len(chunk) <= 4096 for chunk in audio_chunks)
    assert b"".join(audio_chunks) == audio * 2
    assert "voice_request id=voice-test-1" in caplog.text
    assert "stt_ms=" in caplog.text
    assert "ai_ms=25" in caplog.text
    assert transcript not in caplog.text
    assert answer not in caplog.text


def test_voice_websocket_rejects_unauthenticated_connections(monkeypatch):
    monkeypatch.delenv("KASARITA_DEVICE_TOKEN", raising=False)
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)

    with pytest.raises(WebSocketDisconnect) as disconnected:
        with client.websocket_connect("/ws/voice"):
            pass

    assert disconnected.value.code == 1008


def test_audio_endpoint_logs_request_timings_without_transcript(monkeypatch, caplog):
    monkeypatch.setattr("app.main.transcribe_pcm", lambda audio_bytes: None)
    caplog.set_level("INFO", logger="uvicorn.error")
    response = client.post(
        "/audio",
        content=b"\x00\x00\x01\x00",
        headers={
            "Content-Type": "audio/pcm",
            "X-Device-Id": "dev-1",
            "X-Request-Id": "audio-test-1",
        },
    )
    assert response.status_code == 200
    assert response.json() == {
        "status": "accepted",
        "message": "Audio received; speech recognition is not configured.",
        "bytes_received": 4,
        "transcript": None,
        "answer": None,
        "action": None,
        "device_id": "dev-1",
    }
    assert caplog.text.count("voice_request id=audio-test-1") == 1
    assert "stt_ms=" in caplog.text
    assert "ai_ms=0" in caplog.text
    assert "transcript" not in caplog.text


def test_http_fallback_logs_one_combined_voice_timing(monkeypatch, caplog):
    import app.main as main

    request_id = "http-fallback-test-1"
    monkeypatch.setattr(main, "current_user", lambda request: {"id": "student-1"})
    monkeypatch.setattr(main, "transcribe_pcm", lambda audio_bytes: "spoken prompt")

    async def fake_route(text, user_id, session_id, source, on_ai_text=None, timings=None):
        timings["ai_ms"] = 23
        return {"status": "answered", "answer": "Hello there."}

    monkeypatch.setattr(main, "route_conversation_message", fake_route)
    monkeypatch.setattr(
        main,
        "get_audio_settings",
        lambda user_id: {
            "speaker_volume": 100,
            "tts_voice": "en_US-hfc_female-medium.onnx",
        },
    )
    monkeypatch.setattr(main, "synthesize_speech_pcm", lambda *args: b"\x01\x00\x02\x00")
    caplog.set_level("INFO", logger="uvicorn.error")
    headers = {
        "Content-Type": "audio/pcm",
        "X-Request-Id": request_id,
    }

    audio_response = client.post("/audio", content=b"\x00\x00", headers=headers)
    assert audio_response.status_code == 200
    assert request_id not in caplog.text

    tts_response = client.post(
        "/tts",
        json={"text": "Hello there."},
        headers={"X-Request-Id": request_id},
    )

    assert tts_response.status_code == 200
    assert caplog.text.count(f"voice_request id={request_id}") == 1
    assert "ai_ms=23" in caplog.text
    assert "stt_ms=" in caplog.text
    assert "tts_ms=" in caplog.text


def test_audio_endpoint_rejects_unknown_format():
    response = client.post("/audio", content=b"audio", headers={"Content-Type": "audio/wav"})
    assert response.status_code == 200
    assert response.json()["status"] == "error"

def test_esp32_saves_voice_note_only_for_explicit_request(tmp_path, monkeypatch):
    import app.main as main
    from app.mcp import get_voice_notes

    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "voice-notes.db"))
    monkeypatch.setattr(main, "current_user", lambda request: {"id": "student-1"})
    monkeypatch.setattr(main, "transcribe_pcm", lambda audio_bytes: "Save this as a voice note: Review plant cells.")

    response = client.post(
        "/audio",
        content=b"\x00\x00\x01\x00",
        headers={"Content-Type": "audio/pcm", "X-Device-Id": "esp32-s3"},
    )

    payload = response.json()
    assert payload["status"] == "note_saved"
    assert payload["transcript"] == "Review plant cells."
    assert payload["action"]["type"] == "save_voice_note"
    assert [note["transcript"] for note in get_voice_notes("student-1")] == ["Review plant cells."]

def test_regular_esp32_command_is_not_archived_as_a_voice_note(tmp_path, monkeypatch):
    import app.main as main
    from app.mcp import get_voice_notes

    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "voice-command.db"))
    monkeypatch.setattr(main, "current_user", lambda request: {"id": "student-1"})
    monkeypatch.setattr(main, "transcribe_pcm", lambda audio_bytes: "show my tasks")
    monkeypatch.setattr(main, "call_tool", lambda *args, **kwargs: [])

    response = client.post(
        "/audio",
        content=b"\x00\x00\x01\x00",
        headers={"Content-Type": "audio/pcm"},
    )

    assert response.json()["status"] == "action_completed"
    assert get_voice_notes("student-1") == []

def test_voice_note_task_suggestions_are_user_scoped_and_validated(tmp_path, monkeypatch):
    import app.main as main
    from app.mcp import save_voice_note

    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "voice-note-tasks.db"))
    note = save_voice_note("student-1", "Study plant cells and submit the worksheet tomorrow.")
    monkeypatch.setattr(main, "current_user", lambda request: {"id": "student-1"})

    async def fake_completion(system_prompt, transcript, max_tokens=1200):
        assert transcript == note["transcript"]
        return '{"tasks":[{"title":"Study plant cells","subject":"Biology","priority":"medium","due_date":null}]}'

    monkeypatch.setattr(main, "_generate_voice_note_content", fake_completion)
    response = client.post(f"/voice-notes/{note['id']}/tasks")

    assert response.status_code == 200
    assert response.json()["tasks"] == [{
        "title": "Study plant cells",
        "subject": "Biology",
        "priority": "medium",
        "due_date": None,
    }]

    monkeypatch.setattr(main, "current_user", lambda request: {"id": "another-student"})
    denied = client.post(f"/voice-notes/{note['id']}/tasks")
    assert denied.status_code == 404

def test_voice_note_reviewer_is_generated_from_saved_transcript(tmp_path, monkeypatch):
    import app.main as main
    from app.mcp import save_voice_note

    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "voice-note-reviewer.db"))
    note = save_voice_note("student-1", "Plant cells contain chloroplasts.")
    monkeypatch.setattr(main, "current_user", lambda request: {"id": "student-1"})

    async def fake_reviewer(saved_note):
        assert saved_note["transcript"] == note["transcript"]
        return "Plant Cell Reviewer\nKey idea: Chloroplasts support photosynthesis."

    monkeypatch.setattr(main, "generate_voice_note_reviewer", fake_reviewer)
    response = client.post(f"/voice-notes/{note['id']}/reviewer")

    assert response.status_code == 200
    assert response.json()["reviewer"].startswith("Plant Cell Reviewer")

def test_audio_endpoint_returns_ai_answer(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr("app.main.transcribe_pcm", lambda audio_bytes: "How do Python loops work?")

    async def fake_completion(base_url, payload):
        assert payload["messages"][-1]["content"] == "How do Python loops work?"
        assert payload["tools"]
        return {"message": {"content": "A loop repeats a block of code."}}

    monkeypatch.setattr("app.main.request_ai_completion", fake_completion)
    response = client.post(
        "/audio",
        content=b"\x00\x00\x01\x00",
        headers={"Content-Type": "audio/pcm"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "answered"
    assert response.json()["transcript"] == "How do Python loops work?"
    assert response.json()["answer"] == "A loop repeats a block of code."





def test_mcp_tools_can_create_and_complete_task(tmp_path, monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "mcp-tasks.db"))
    tools_response = client.get("/mcp/tools")
    assert tools_response.status_code == 200
    assert {tool["name"] for tool in tools_response.json()["tools"]} == {
        "create_task",
        "get_tasks",
        "search_tasks",
        "get_top_priority_task",
        "get_user_overview",
        "get_voice_notes",
        "save_voice_note",
        "complete_task",
        "delete_task",
        "create_reminder",
        "get_schedule",
        "complete_reminder",
        "delete_reminder",
        "start_study_session",
        "pause_study_session",
        "resume_study_session",
        "stop_study_session",
        "get_study_stats",
        "get_due_soon",
        "list_subjects",
    }


    create_response = client.post(
        "/mcp/call",
        json={"name": "create_task", "arguments": {"title": "math homework", "subject": "Math"}},
    )
    created_task = create_response.json()["result"]
    assert create_response.json()["status"] == "ok"
    assert created_task["title"] == "Math homework"
    assert created_task["status"] == "pending"

    complete_response = client.post(
        "/mcp/call",
        json={"name": "complete_task", "arguments": {"task_id": created_task["id"]}},
    )
    assert complete_response.json()["result"]["status"] == "completed"
    assert complete_response.json()["result"]["completed_on"]


def test_mcp_rejects_unknown_tools():
    response = client.post("/mcp/call", json={"name": "delete_everything", "arguments": {}})
    assert response.json()["status"] == "error"


def test_task_rest_endpoints(tmp_path, monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "tasks.db"))
    create_response = client.post(
        "/tasks",
        json={"arguments": {"title": "REST task", "subject": "Programming", "status": "pending"}},
    )
    assert create_response.json()["status"] == "ok"
    task = create_response.json()["task"]
    assert task["subject"] == "Programming"
    assert task["status"] == "pending"

    list_response = client.get("/tasks")
    saved_task = next(item for item in list_response.json()["tasks"] if item["id"] == task["id"])
    assert saved_task["status"] == "pending"

    progress_response = client.patch(
        f"/tasks/{task['id']}",
        json={"arguments": {"status": "in_progress"}},
    )
    assert progress_response.json()["task"]["status"] == "in_progress"

    update_response = client.patch(
        f"/tasks/{task['id']}",
        json={"arguments": {"title": "updated task title", "status": "done", "subject": "Algorithms"}},
    )
    assert update_response.json()["task"]["title"] == "Updated task title"
    assert update_response.json()["task"]["status"] == "completed"
    assert update_response.json()["task"]["subject"] == "Algorithms"
    completed_on = update_response.json()["task"]["completed_on"]
    assert completed_on

    refreshed_task = next(
        item for item in client.get("/tasks").json()["tasks"] if item["id"] == task["id"]
    )
    assert refreshed_task["completed_on"] == completed_on

    reopened_response = client.patch(
        f"/tasks/{task['id']}",
        json={"arguments": {"status": "pending"}},
    )
    assert reopened_response.json()["task"]["completed_on"] is None

    delete_response = client.delete(f"/tasks/{task['id']}")
    assert delete_response.json()["status"] == "ok"


def test_legacy_task_database_adds_default_subject(tmp_path, monkeypatch):
    import sqlite3
    from app.mcp import get_tasks

    database_path = tmp_path / "legacy-tasks.db"
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT NOT NULL, due_date TEXT, "
            "priority TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?)",
            ("legacy-task", "Old task", None, "normal", "pending", "2030-01-01T00:00:00+00:00"),
        )
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(database_path))

    task = get_tasks()[0]
    assert task["subject"] == "General"
    assert task["priority"] == "medium"
    assert task["completed_on"] is None


def test_task_priorities_are_limited_to_low_medium_high(tmp_path, monkeypatch):
    from app.mcp import create_task, get_tasks, update_task

    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "task-priorities.db"))

    task = create_task("Legacy priority", priority="normal")
    assert task["priority"] == "medium"

    updated = update_task(task["id"], {"priority": "not-a-priority"})
    assert updated["priority"] == "medium"
    assert {item["priority"] for item in get_tasks()} == {"medium"}


def test_create_voice_task_works_with_legacy_supabase_schema(monkeypatch):
    from app.mcp import create_task

    requests = []

    def fake_supabase_request(method, table, **kwargs):
        requests.append(kwargs["json"])
        if "subject" in kwargs["json"]:
            raise ValueError("Supabase returned HTTP 400: Could not find the 'subject' column in the schema cache")
        return [{**kwargs["json"]}]

    monkeypatch.setattr("app.mcp.use_supabase", lambda: True)
    monkeypatch.setattr("app.mcp.supabase_request", fake_supabase_request)

    task = create_task("Call Mom")

    assert len(requests) == 2
    assert "subject" in requests[0]
    assert "subject" not in requests[1]
    assert task["subject"] == "General"


def test_update_task_works_with_legacy_supabase_schema(monkeypatch):
    from app.mcp import update_task

    requests = []

    def fake_supabase_request(method, table, **kwargs):
        requests.append(kwargs["json"])
        if "subject" in kwargs["json"]:
            raise ValueError("Supabase returned HTTP 400: Could not find the 'subject' column in the schema cache")
        return [{"id": "task-1", **kwargs["json"]}]

    monkeypatch.setattr("app.mcp.use_supabase", lambda: True)
    monkeypatch.setattr("app.mcp.find_task_id", lambda task_id: task_id)
    monkeypatch.setattr("app.mcp.supabase_request", fake_supabase_request)

    task = update_task("task-1", {"title": "Renamed task", "subject": "General"})

    assert len(requests) == 2
    assert requests[0]["title"] == "Renamed task"
    assert "subject" in requests[0]
    assert requests[1]["title"] == "Renamed task"
    assert "subject" not in requests[1]
    assert task["title"] == "Renamed task"
    assert task["subject"] == "General"


def test_custom_subject_requires_updated_supabase_schema(monkeypatch):
    from app.mcp import create_task

    def fake_supabase_request(method, table, **kwargs):
        raise ValueError("Could not find the 'subject' column in the schema cache")

    monkeypatch.setattr("app.mcp.use_supabase", lambda: True)
    monkeypatch.setattr("app.mcp.supabase_request", fake_supabase_request)

    try:
        create_task("Call Mom", subject="Programming")
    except ValueError as error:
        assert "Run backend/supabase_schema.sql" in str(error)
    else:
        raise AssertionError("Expected updated Supabase schema to be required")


def test_reminders_rest_endpoint(tmp_path, monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "reminders.db"))
    create_response = client.post(
        "/reminders",
        json={"title": "Call Mom", "remind_at": "2030-11-10T09:30:00"},
    )
    assert create_response.json()["status"] == "ok"
    reminder = create_response.json()["reminder"]
    assert reminder["remind_at"] == "2030-11-10T01:30:00+00:00"

    list_response = client.get("/reminders")
    assert list_response.json()["reminders"] == [reminder]
    assert reminder["status"] == "pending"

    complete_response = client.patch(f"/reminders/{reminder['id']}")
    assert complete_response.json()["status"] == "ok"
    assert complete_response.json()["reminder"]["status"] == "completed"
    assert client.get("/reminders").json()["reminders"][0]["status"] == "completed"

    delete_response = client.delete(f"/reminders/{reminder['id']}")
    assert delete_response.json()["status"] == "ok"
    assert client.get("/reminders").json()["reminders"] == []


def test_existing_reminder_database_gets_pending_status_migration(tmp_path, monkeypatch):
    import sqlite3
    from app.mcp import get_schedule

    database_path = tmp_path / "legacy-reminders.db"
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "CREATE TABLE reminders (id TEXT PRIMARY KEY, title TEXT NOT NULL, remind_at TEXT, created_at TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO reminders VALUES (?, ?, ?, ?)",
            ("reminder-1", "Call Mom", None, "2030-01-01T00:00:00+00:00"),
        )

    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(database_path))

    assert get_schedule() == [{
        "id": "reminder-1",
        "title": "Call Mom",
        "remind_at": None,
        "created_at": "2030-01-01T00:00:00+00:00",
        "status": "pending",
    }]


def test_voice_command_creates_task_without_ai(tmp_path, monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "voice-task.db"))
    monkeypatch.setattr("app.main.transcribe_pcm", lambda audio_bytes: "add Math task Math homework tomorrow")
    response = client.post("/audio", content=b"\x00\x00\x01\x00", headers={"Content-Type": "audio/pcm"})

    payload = response.json()
    assert payload["status"] == "action_completed"
    assert payload["action"]["tool"] == "create_task"
    assert payload["action"]["result"]["title"] == "Math homework"
    from app.mcp import resolve_calendar_date
    assert payload["action"]["result"]["due_date"] == resolve_calendar_date("tomorrow")


def test_audio_broadcast_includes_event_id_for_duplicate_delivery_deduplication(tmp_path, monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "audio-event-id.db"))
    monkeypatch.setattr("app.main.transcribe_pcm", lambda audio_bytes: "add Math task Math homework")

    with client.websocket_connect("/ws") as websocket:
        response = client.post(
            "/audio",
            content=b"\x00\x00\x01\x00",
            headers={"Content-Type": "audio/pcm"},
        )
        event = websocket.receive_json()

    assert response.json()["status"] == "action_completed"
    assert event["source"] == "esp32"
    assert event["event_id"]
    assert event["transcript"] == "add Math task Math homework"


def test_set_up_review_tasks_voice_command_creates_task_not_reminder(tmp_path, monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "review-tasks.db"))
    monkeypatch.setattr(
        "app.main.transcribe_pcm",
        lambda audio_bytes: "set up Math review tasks for programming languages on November 15, 2026",
    )

    response = client.post(
        "/audio",
        content=b"\x00\x00\x01\x00",
        headers={"Content-Type": "audio/pcm", "X-Device-Id": "esp32-s3"},
    )

    payload = response.json()
    assert payload["status"] == "action_completed"
    assert payload["action"]["tool"] == "create_task"
    assert payload["action"]["result"]["title"] == "Review tasks for programming languages"
    assert payload["action"]["result"]["due_date"] == "2026-11-15"
    assert len(client.get("/tasks").json()["tasks"]) == 1
    assert client.get("/reminders").json()["reminders"] == []


def test_command_storage_failure_does_not_claim_task_was_saved(monkeypatch):
    monkeypatch.setattr(
        "app.main.call_tool",
        lambda tool_name, arguments, user_id=None, **kwargs: (_ for _ in ()).throw(ValueError("Storage unavailable")),
    )

    response = client.post("/chat", json={"text": "set up Math review tasks"})

    assert response.status_code == 200
    assert response.json()["status"] == "error"
    assert "couldn't save" in response.json()["reply"].lower()


def test_spoken_calendar_dates_resolve_in_manila_calendar(monkeypatch):
    from datetime import date
    import app.mcp as mcp

    extract_calendar_date = mcp.extract_calendar_date
    interpret_command = mcp.interpret_command

    today = date(2026, 11, 10)
    monkeypatch.setattr(mcp, "manila_today", lambda now=None: today)
    assert extract_calendar_date("Finish report due on November 10", today) == (
        "Finish report",
        "2026-11-10",
    )
    assert extract_calendar_date("Finish report tomorrow", today) == (
        "Finish report",
        "2026-11-11",
    )
    assert extract_calendar_date("Finish report today", today) == (
        "Finish report",
        "2026-11-10",
    )
    assert extract_calendar_date("Finish report on Thursday", today) == (
        "Finish report",
        "2026-11-12",
    )
    assert extract_calendar_date("Finish report on Tuesday", today) == (
        "Finish report",
        "2026-11-17",
    )
    assert extract_calendar_date("Finish report by November 9", today) == (
        "Finish report",
        "2027-11-09",
    )
    assert extract_calendar_date("Finish report due on November tenth", today) == (
        "Finish report",
        "2026-11-10",
    )

    assert interpret_command("remind me to call Mom on Thursday") == (
        "create_reminder",
        {"title": "call Mom", "remind_at": "2026-11-12"},
    )
    assert interpret_command("remind me about my dentist appointment tomorrow") == (
        "create_reminder",
        {"title": "dentist appointment", "remind_at": "2026-11-11"},
    )
    assert interpret_command("add task about my programming assignment tomorrow") == (
        "create_task",
        {"title": "programming assignment", "due_date": "2026-11-11"},
    )
    assert interpret_command("set up review tasks for programming languages on November 15, 2026") == (
        "create_task",
        {"title": "review tasks for programming languages", "due_date": "2026-11-15"},
    )
    assert interpret_command("I've set up the review tasks for programming languages on November 15, 2026") == (
        "create_task",
        {"title": "review tasks for programming languages", "due_date": "2026-11-15"},
    )


def test_task_and_reminder_tools_normalize_spoken_dates(tmp_path, monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "calendar.db"))
    from app.mcp import create_reminder, create_task, resolve_calendar_date, update_task

    task = create_task("about my Finish report due on November 10, 2030")
    assert task["title"] == "Finish report"
    assert task["due_date"] == "2030-11-10"
    updated = update_task(task["id"], {"due_date": "November 11, 2030"})
    assert updated["due_date"] == "2030-11-11"

    reminder = create_reminder("about my Call Mom tomorrow")
    assert reminder["title"] == "Call Mom"
    assert reminder["remind_at"] == resolve_calendar_date("tomorrow")


def test_create_reminder_retries_legacy_supabase_without_status(monkeypatch):
    from app.mcp import create_reminder

    requests = []

    def fake_supabase_request(method, table, **kwargs):
        requests.append(kwargs["json"])
        if "status" in kwargs["json"]:
            raise ValueError("Supabase returned HTTP 400: Could not find the 'status' column in the schema cache")
        return [{**kwargs["json"]}]

    monkeypatch.setattr("app.mcp.use_supabase", lambda: True)
    monkeypatch.setattr("app.mcp.supabase_request", fake_supabase_request)

    reminder = create_reminder("Call Mom", "2030-11-10")

    assert len(requests) == 2
    assert "status" in requests[0]
    assert "status" not in requests[1]
    assert reminder["status"] == "pending"


def test_create_reminder_does_not_retry_other_supabase_errors(monkeypatch):
    from app.mcp import create_reminder

    def fake_supabase_request(method, table, **kwargs):
        raise ValueError("Could not reach Supabase")

    monkeypatch.setattr("app.mcp.use_supabase", lambda: True)
    monkeypatch.setattr("app.mcp.supabase_request", fake_supabase_request)

    try:
        create_reminder("Call Mom", "2030-11-10")
    except ValueError as error:
        assert str(error) == "Could not reach Supabase"
    else:
        raise AssertionError("Expected the Supabase error to be raised")


def test_voice_question_still_uses_ai(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr("app.main.transcribe_pcm", lambda audio_bytes: "How do Python loops work?")

    async def fake_completion(base_url, payload):
        assert payload["messages"][-1]["content"] == "How do Python loops work?"
        assert payload["tools"]
        return {"message": {"content": "A loop repeats code."}}

    monkeypatch.setattr("app.main.request_ai_completion", fake_completion)
    response = client.post("/audio", content=b"\x00\x00\x01\x00", headers={"Content-Type": "audio/pcm"})

    assert response.json()["status"] == "answered"
    assert response.json()["answer"] == "A loop repeats code."





def test_mcp_data_survives_module_reload(tmp_path, monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "kasarita.db"))
    import importlib
    import app.mcp as mcp

    importlib.reload(mcp)
    created = mcp.create_task("Persistent task")
    importlib.reload(mcp)

    saved_tasks = mcp.get_tasks()
    assert any(task["id"] == created["id"] for task in saved_tasks)


def test_ask_requires_configuration(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    response = client.post("/ask", json={"question": "How do Python loops work?"})
    assert response.status_code == 200
    assert response.json()["status"] == "not_configured"


def test_ask_rejects_empty_questions():
    response = client.post("/ask", json={"question": "   "})
    assert response.status_code == 200
    assert response.json()["status"] == "error"


def test_flexible_voice_task_commands(tmp_path, monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "flexible-voice-tasks.db"))
    # 1. New task with flexible prefix
    monkeypatch.setattr("app.main.transcribe_pcm", lambda audio_bytes: "new Math task Read documentation tomorrow")
    res1 = client.post("/audio", content=b"\x00\x00\x01\x00", headers={"Content-Type": "audio/pcm"})
    assert res1.json()["status"] == "action_completed"
    assert res1.json()["action"]["tool"] == "create_task"
    assert res1.json()["action"]["result"]["title"] == "Read documentation"
    from app.mcp import resolve_calendar_date
    assert res1.json()["action"]["result"]["due_date"] == resolve_calendar_date("tomorrow")

    # 2. Add a task to prefix
    monkeypatch.setattr("app.main.transcribe_pcm", lambda audio_bytes: "add Math task study embedded systems")
    res2 = client.post("/audio", content=b"\x00\x00\x01\x00", headers={"Content-Type": "audio/pcm"})
    assert res2.json()["status"] == "action_completed"
    assert res2.json()["action"]["result"]["title"] == "Study embedded systems"

    # 3. List tasks
    monkeypatch.setattr("app.main.transcribe_pcm", lambda audio_bytes: "show tasks")
    res3 = client.post("/audio", content=b"\x00\x00\x01\x00", headers={"Content-Type": "audio/pcm"})
    assert res3.json()["status"] == "action_completed"
    assert res3.json()["action"]["tool"] == "get_tasks"

    # 5. Punctuated transcript from Whisper (e.g. comma after task)
    monkeypatch.setattr("app.main.transcribe_pcm", lambda audio_bytes: "Add Math finish embedded systems lab.")
    res5 = client.post("/audio", content=b"\x00\x00\x01\x00", headers={"Content-Type": "audio/pcm"})
    assert res5.json()["status"] == "action_completed"
    assert res5.json()["action"]["tool"] == "create_task"
    assert res5.json()["action"]["result"]["title"] == "Finish embedded systems lab"
