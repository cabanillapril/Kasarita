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


@pytest.mark.parametrize("model_name", ["small.en", "base.en"])
def test_transcribe_pcm_uses_selected_whisper_model(monkeypatch, model_name):
    from app import main

    model_args = {}
    whisper_module = ModuleType("faster_whisper")

    def fake_whisper_model(name, **kwargs):
        model_args["name"] = name
        model_args["kwargs"] = kwargs
        return SimpleNamespace(
            transcribe=lambda wav, **options: (
                [SimpleNamespace(text=" whisper alternative ")],
                None,
            )
        )

    whisper_module.WhisperModel = fake_whisper_model
    monkeypatch.setitem(sys.modules, "faster_whisper", whisper_module)
    monkeypatch.delenv("KASARITA_STT_ENGINE", raising=False)
    main.get_transcription_model.cache_clear()

    try:
        assert main.transcribe_pcm(b"\x00\x00", model_name) == "whisper alternative"
    finally:
        main.get_transcription_model.cache_clear()

    assert model_args == {
        "name": model_name,
        "kwargs": {"device": "cpu", "compute_type": "int8"},
    }


def test_health_endpoint():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_chip_enrollment_scan_returns_scanned_uid_to_owner(monkeypatch):
    from app import main

    monkeypatch.setattr(main, "active_chip_enrollment_scan", None)
    monkeypatch.setattr(main, "device_sessions", {})
    monkeypatch.setattr(
        main,
        "current_user",
        lambda request: {"id": "scan-owner", "email": "owner@example.test"},
    )
    monkeypatch.setenv("KASARITA_DEVICE_TOKEN", "test-device-token")

    started = client.post("/auth/chip/enroll/scan/start")
    challenge_id = started.json()["challenge_id"]
    pending = client.get(f"/auth/chip/enroll/scan/{challenge_id}")
    reported = client.post(
        "/auth/chip/enroll/scan/report",
        json={"chip_uid": "a1b2c3d4"},
        headers={
            "X-Device-Token": "test-device-token",
            "X-Device-Id": "esp32-s3",
        },
    )
    scanned = client.get(f"/auth/chip/enroll/scan/{challenge_id}")

    assert started.status_code == 200
    assert pending.json() == {"status": "pending"}
    assert reported.json() == {"status": "scanned"}
    assert scanned.json() == {"status": "scanned", "chip_uid": "A1B2C3D4"}
    assert client.get(f"/auth/chip/enroll/scan/{challenge_id}").status_code == 404
    assert main.device_sessions == {}


def test_chip_verification_requires_configured_matching_device_token(monkeypatch):
    from app import main

    monkeypatch.delenv("KASARITA_DEVICE_TOKEN", raising=False)
    response = client.post(
        "/auth/chip/verify",
        json={"chip_uid": "A1B2C3D4"},
        headers={"X-Device-Id": "esp32-s3"},
    )
    assert response.status_code == 503
    report = client.post(
        "/auth/chip/enroll/scan/report",
        json={"chip_uid": "A1B2C3D4"},
        headers={"X-Device-Id": "esp32-s3"},
    )
    assert report.status_code == 503

    monkeypatch.setenv("KASARITA_DEVICE_TOKEN", "configured-secret")
    response = client.post(
        "/auth/chip/verify",
        json={"chip_uid": "A1B2C3D4"},
        headers={
            "X-Device-Token": "wrong-secret",
            "X-Device-Id": "esp32-s3",
        },
    )
    assert response.status_code == 401


def test_device_subjects_are_scoped_to_the_active_user(tmp_path, monkeypatch):
    from app import main, mcp

    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "device-scope.db"))
    monkeypatch.setenv("KASARITA_DEVICE_TOKEN", "test-device-token")
    monkeypatch.setattr(
        main,
        "device_sessions",
        {
            "esp32-a": {
                "user": {"id": "student-a", "name": "Student A"},
                "chip_uid": "A1A1",
                "last_activity_at": main.time.time(),
            },
            "esp32-b": {
                "user": {"id": "student-b", "name": "Student B"},
                "chip_uid": "B2B2",
                "last_activity_at": main.time.time(),
            },
        },
    )
    mcp.initialize_database()
    headers_a = {
        "X-Device-Token": "test-device-token",
        "X-Device-Id": "esp32-a",
    }
    headers_b = {
        "X-Device-Token": "test-device-token",
        "X-Device-Id": "esp32-b",
    }

    created = client.post("/subjects", headers=headers_a, json={"name": "A private subject"})
    subjects_b = client.get("/subjects", headers=headers_b)

    assert created.status_code == 201
    assert subjects_b.status_code == 200
    assert "A private subject" not in {
        subject["name"] for subject in subjects_b.json()["subjects"]
    }


def test_signed_out_device_does_not_fall_back_to_local_user(monkeypatch):
    from app import main

    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DEVICE_TOKEN", "test-device-token")
    monkeypatch.setattr(main, "device_sessions", {})

    response = client.get(
        "/subjects",
        headers={
            "X-Device-Token": "test-device-token",
            "X-Device-Id": "esp32-s3",
        },
    )

    assert response.status_code == 401
    assert "Tap your RFID card" in response.json()["detail"]


def test_card_login_web_challenge_routes_are_removed():
    assert client.post("/auth/chip/login/start").status_code == 404
    assert client.get("/auth/chip/login/status/not-a-challenge").status_code == 404


def test_tapping_same_card_signs_out_and_clears_device_pending_state(tmp_path, monkeypatch):
    from app import main, mcp

    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "chip-auth.db"))
    monkeypatch.setenv("KASARITA_DEVICE_TOKEN", "test-device-token")
    monkeypatch.setattr(main, "device_sessions", {})
    mcp.initialize_database()
    mcp.enroll_chip("student-a", "A1B2C3D4")
    headers = {
        "X-Device-Token": "test-device-token",
        "X-Device-Id": "esp32-s3",
    }

    signed_in = client.post(
        "/auth/chip/verify",
        headers=headers,
        json={"chip_uid": "A1B2C3D4"},
    )
    main.pending_task_deletions["student-a"] = {"mode": "confirm"}
    main.pending_study_sessions["student-a"] = {"duration_minutes": 25}
    main.pending_voice_notes.add("student-a")
    signed_out = client.post(
        "/auth/chip/verify",
        headers=headers,
        json={"chip_uid": "A1B2C3D4"},
    )

    assert signed_in.json()["status"] == "signed_in"
    assert signed_out.json() == {"status": "signed_out"}
    assert "esp32-s3" not in main.device_sessions
    assert "student-a" not in main.pending_task_deletions
    assert "student-a" not in main.pending_study_sessions
    assert "student-a" not in main.pending_voice_notes


def test_running_web_study_session_does_not_block_card_switch(
    tmp_path,
    monkeypatch,
):
    from app import main, mcp

    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "card-switch.db"))
    monkeypatch.setenv("KASARITA_DEVICE_TOKEN", "test-device-token")
    monkeypatch.setattr(main, "device_sessions", {})
    mcp.initialize_database()
    mcp.enroll_chip("student-a", "A1A1A1A1")
    mcp.enroll_chip("student-b", "B2B2B2B2")
    subject = mcp.create_subject("student-a", "Math")
    session = mcp.start_study_session("student-a", subject["id"], source="web")
    headers = {
        "X-Device-Token": "test-device-token",
        "X-Device-Id": "esp32-s3",
    }
    client.post(
        "/auth/chip/verify",
        headers=headers,
        json={"chip_uid": "A1A1A1A1"},
    )

    switched = client.post(
        "/auth/chip/verify",
        headers=headers,
        json={"chip_uid": "B2B2B2B2"},
    )

    assert switched.status_code == 200
    assert switched.json()["status"] == "signed_in"
    assert main.device_sessions["esp32-s3"]["user"]["id"] == "student-b"
    assert mcp.get_open_study_session("student-a")["id"] == session["id"]
    mcp.cancel_study_session("student-a", session["id"])


def test_device_session_persists_until_card_tap(
    tmp_path,
    monkeypatch,
):
    from app import main, mcp

    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "device-idle.db"))
    monkeypatch.setenv("KASARITA_DEVICE_TOKEN", "test-device-token")
    monkeypatch.setattr(main, "device_sessions", {})
    mcp.initialize_database()
    subject = mcp.create_subject("student-a", "Math")
    session = mcp.start_study_session("student-a", subject["id"], source="device")
    headers = {
        "X-Device-Token": "test-device-token",
        "X-Device-Id": "esp32-s3",
    }
    main.device_sessions["esp32-s3"] = {
        "user": {"id": "student-a", "name": "Student A"},
        "chip_uid": "A1A1A1A1",
        "last_activity_at": main.time.time() - 10,
    }

    persisted_device = client.get("/study-sessions/open", headers=headers)

    assert persisted_device.status_code == 200
    assert persisted_device.json()["device_user"]["name"] == "Student A"
    assert "esp32-s3" in main.device_sessions
    assert mcp.get_open_study_session("student-a")["id"] == session["id"]
    mcp.cancel_study_session("student-a", session["id"])


def test_unlinking_rfid_card_only_removes_current_users_card(tmp_path, monkeypatch):
    from app import main, mcp

    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "chip-unlink.db"))
    monkeypatch.setattr(main, "current_user", lambda request: {"id": "student-a"})
    mcp.initialize_database()
    mcp.enroll_chip("student-a", "A1A1A1A1")
    mcp.enroll_chip("student-b", "B2B2B2B2")

    linked = client.get("/auth/chip/enroll")
    removed = client.delete("/auth/chip/enroll")
    still_linked_b = mcp.verify_chip("B2B2B2B2")

    assert linked.json() == {"chip_uid": "A1A1A1A1"}
    assert removed.json() == {"status": "ok", "unlinked": True}
    assert mcp.verify_chip("A1A1A1A1") is None
    assert still_linked_b == "student-b"


def test_chip_enrollment_scan_is_limited_to_one_active_scan(monkeypatch):
    from app import main

    monkeypatch.setattr(main, "active_chip_enrollment_scan", None)
    monkeypatch.setattr(main, "current_user", lambda request: {"id": "scan-owner"})

    assert client.post("/auth/chip/enroll/scan/start").status_code == 200
    conflict = client.post("/auth/chip/enroll/scan/start")

    assert conflict.status_code == 409


def test_tts_endpoint_returns_16khz_pcm_and_logs_piper_engine(monkeypatch, caplog):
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
        headers={"X-Request-Id": "tts-test-1"},
    )

    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/pcm"
    assert response.headers["x-audio-sample-rate"] == "16000"
    assert response.content == audio
    assert "voice_request id=tts-test-1" in caplog.text
    assert "stt_ms=0 ai_ms=0 tts_ms=" in caplog.text
    assert "stt_engine=not_started" in caplog.text
    assert "tts_engine=piper" in caplog.text
    assert "Hello Kasarita" not in caplog.text


def test_audio_settings_save_and_validate_volume(tmp_path, monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.delenv("AZURE_SPEECH_KEY", raising=False)
    monkeypatch.delenv("AZURE_SPEECH_REGION", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "audio-settings.db"))

    saved = client.put("/settings/audio", json={"speaker_volume": 35})
    saved_model = client.put("/settings/audio", json={"stt_model": "base.en"})
    loaded = client.get("/settings/audio")
    invalid = client.put("/settings/audio", json={"speaker_volume": 101})
    invalid_rate = client.put("/settings/audio", json={"tts_rate": "extreme"})
    invalid_model = client.put("/settings/audio", json={"stt_model": "large-v3"})
    removed_model = client.put("/settings/audio", json={"stt_model": "sherpa"})

    assert saved.status_code == 200
    assert saved.json() == {"speaker_volume": 35}
    assert saved_model.status_code == 200
    assert saved_model.json() == {"stt_model": "base.en"}
    assert loaded.status_code == 200
    assert loaded.json()["speaker_volume"] == 35
    assert loaded.json()["stt_model"] == "base.en"
    assert {model["id"] for model in loaded.json()["stt_models"]} == {
        "small.en",
        "base.en",
    }
    assert loaded.json()["tts_voice"] == "en_US-hfc_female-medium.onnx"
    assert loaded.json()["tts_rate"] == "normal"
    assert any(voice["id"] == "en_US-hfc_female-medium.onnx" for voice in loaded.json()["tts_voices"])
    base_model = next(model for model in loaded.json()["stt_models"] if model["id"] == "base.en")
    assert base_model["label"] == "Whisper base.en (less accurate, faster)"
    assert invalid.status_code == 422
    assert invalid_rate.status_code == 422
    assert invalid_model.status_code == 422
    assert removed_model.status_code == 422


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
        "stt_model": "base.en",
    }


def test_audio_settings_include_and_save_azure_voices(tmp_path, monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "voice-provider.db"))
    monkeypatch.setenv("AZURE_SPEECH_KEY", "test-key")
    monkeypatch.setenv("AZURE_SPEECH_REGION", "eastus")

    voice_response = client.put(
        "/settings/audio",
        json={"tts_voice": "azure:en-US-AmberNeural"},
    )
    rate_response = client.put("/settings/audio", json={"tts_rate": "slow"})
    stt_response = client.put("/settings/audio", json={"stt_model": "azure"})
    loaded = client.get("/settings/audio")

    assert voice_response.status_code == 200
    assert voice_response.json() == {"tts_voice": "azure:en-US-AmberNeural"}
    assert rate_response.status_code == 200
    assert rate_response.json() == {"tts_rate": "slow"}
    assert stt_response.status_code == 200
    assert stt_response.json() == {"stt_model": "azure"}
    assert loaded.json()["tts_voice"] == "azure:en-US-AmberNeural"
    assert loaded.json()["tts_rate"] == "slow"
    assert loaded.json()["stt_model"] == "azure"
    assert any(model["id"] == "azure" for model in loaded.json()["stt_models"])
    azure_stt = next(model for model in loaded.json()["stt_models"] if model["id"] == "azure")
    assert azure_stt["label"] == "Azure Speech-to-Text (online)"
    azure_voice = next(
        voice for voice in loaded.json()["tts_voices"]
        if voice["id"] == "azure:en-US-AmberNeural"
    )
    assert azure_voice["label"] == "Amber (online, female)"
    assert azure_voice["available"] is True
    voice_labels = {voice["id"]: voice["label"] for voice in loaded.json()["tts_voices"]}
    assert voice_labels["azure:en-US-Bree:DragonHDLatestNeural"] == "Bree (online, female)"
    assert voice_labels["azure:en-US-Jane:DragonHDLatestNeural"] == "Jane (online, female)"
    assert voice_labels["azure:en-US-BrandonMultilingualNeural"] == "Brandon (online, male)"
    assert voice_labels["azure:en-US-Tyler:DragonHDFlashLatestNeural"] == "Tyler (online, male)"
    assert {voice["id"] for voice in loaded.json()["tts_voices"]} == {
        "en_US-hfc_female-medium.onnx",
        "en_US-hfc_male-medium.onnx",
        "azure:en-US-Bree:DragonHDLatestNeural",
        "azure:en-US-AmberNeural",
        "azure:en-US-Jane:DragonHDLatestNeural",
        "azure:en-US-BrandonMultilingualNeural",
        "azure:en-US-Tyler:DragonHDFlashLatestNeural",
    }


def test_tts_voice_catalog_excludes_unlisted_piper_models(tmp_path, monkeypatch):
    import app.main as main

    for model_name in (
        "en_US-hfc_female-medium.onnx",
        "en_US-hfc_male-medium.onnx",
        "en_US-lessac-medium.onnx",
    ):
        (tmp_path / model_name).touch()
    monkeypatch.setattr(main, "piper_models_directory", lambda: tmp_path)

    offline_voice_ids = {
        voice["id"] for voice in main.available_tts_voices()
        if voice["label"].endswith("(offline)")
    }

    assert offline_voice_ids == {
        "en_US-hfc_female-medium.onnx",
        "en_US-hfc_male-medium.onnx",
    }


def test_removed_saved_voice_is_replaced_with_default(monkeypatch):
    import app.main as main

    saved_updates = []
    monkeypatch.setattr(
        main,
        "get_audio_settings",
        lambda user_id: {
            "speaker_volume": 100,
            "tts_voice": "en_US-lessac-medium.onnx",
            "tts_rate": "normal",
            "stt_model": "base.en",
        },
    )

    def save_voice(user_id, updates):
        saved_updates.append((user_id, updates))
        return {
            "speaker_volume": 100,
            "tts_voice": main.DEFAULT_TTS_VOICE,
            "tts_rate": "normal",
            "stt_model": "base.en",
        }

    monkeypatch.setattr(main, "save_audio_settings", save_voice)

    settings = main._get_audio_settings_for_user("student-1")

    assert settings["tts_voice"] == main.DEFAULT_TTS_VOICE
    assert saved_updates == [("student-1", {"tts_voice": main.DEFAULT_TTS_VOICE})]


def test_existing_sherpa_preference_migrates_to_base_en(tmp_path, monkeypatch):
    database = tmp_path / "sherpa-preferences.db"
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(database))
    monkeypatch.delenv("AZURE_SPEECH_KEY", raising=False)
    monkeypatch.delenv("AZURE_SPEECH_REGION", raising=False)
    with sqlite3.connect(database) as connection:
        connection.execute(
            """
            CREATE TABLE user_preferences (
                user_id TEXT PRIMARY KEY,
                speaker_volume INTEGER NOT NULL DEFAULT 100,
                tts_voice TEXT NOT NULL DEFAULT 'en_US-hfc_female-medium.onnx',
                tts_rate TEXT NOT NULL DEFAULT 'normal',
                stt_provider TEXT NOT NULL DEFAULT 'local',
                stt_model TEXT NOT NULL DEFAULT 'base.en'
                    CHECK (stt_model IN ('azure', 'sherpa', 'small.en', 'base.en')),
                updated_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            INSERT INTO user_preferences (
                user_id, stt_model, updated_at
            ) VALUES (?, ?, ?)
            """,
            ("existing-user", "sherpa", "2024-01-01T00:00:00Z"),
        )

    from app.mcp import get_audio_settings

    settings = get_audio_settings("existing-user")

    assert settings["stt_model"] == "base.en"
    with sqlite3.connect(database) as connection:
        assert connection.execute(
            "SELECT stt_model FROM user_preferences WHERE user_id = ?",
            ("existing-user",),
        ).fetchone()[0] == "base.en"


def test_transcribe_pcm_uses_azure_streaming_recognizer(monkeypatch):
    from app import main

    writes = []
    format_args = {}
    speech_config_args = {}

    class FakePushStream:
        def __init__(self, stream_format):
            self.stream_format = stream_format
            self.closed = False

        def write(self, chunk):
            writes.append(chunk)

        def close(self):
            self.closed = True

    class FakeRecognizer:
        def __init__(self, speech_config, audio_config):
            self.speech_config = speech_config
            self.audio_config = audio_config

        def recognize_once_async(self):
            return SimpleNamespace(
                get=lambda: SimpleNamespace(
                    reason=1,
                    text="  hello from Azure  ",
                )
            )

    def speech_config(**kwargs):
        speech_config_args.update(kwargs)
        return SimpleNamespace()

    def audio_format(**kwargs):
        format_args.update(kwargs)
        return SimpleNamespace()

    speech_module = ModuleType("azure.cognitiveservices.speech")
    speech_module.SpeechConfig = speech_config
    speech_module.SpeechRecognizer = FakeRecognizer
    speech_module.ResultReason = SimpleNamespace(
        RecognizedSpeech=1,
        NoMatch=2,
        Canceled=3,
    )
    speech_module.CancellationDetails = SimpleNamespace(
        from_result=lambda result: SimpleNamespace(reason="Error", error_code="Test")
    )
    speech_module.audio = SimpleNamespace(
        AudioStreamFormat=audio_format,
        PushAudioInputStream=FakePushStream,
        AudioConfig=lambda stream: SimpleNamespace(stream=stream),
    )
    azure_module = ModuleType("azure")
    azure_module.__path__ = []
    cognitiveservices_module = ModuleType("azure.cognitiveservices")
    cognitiveservices_module.__path__ = []
    cognitiveservices_module.speech = speech_module
    monkeypatch.setitem(sys.modules, "azure", azure_module)
    monkeypatch.setitem(sys.modules, "azure.cognitiveservices", cognitiveservices_module)
    monkeypatch.setitem(sys.modules, "azure.cognitiveservices.speech", speech_module)
    monkeypatch.setenv("AZURE_SPEECH_KEY", "test-key")
    monkeypatch.setenv("AZURE_SPEECH_REGION", "eastus")

    transcript = main.transcribe_pcm(b"\x00" * 6400, "azure")

    assert transcript == "hello from Azure"
    assert speech_config_args == {"subscription": "test-key", "region": "eastus"}
    assert format_args == {
        "samples_per_second": 16000,
        "bits_per_sample": 16,
        "channels": 1,
    }
    assert [len(chunk) for chunk in writes] == [3200, 3200]


def test_legacy_supabase_audio_settings_default_rate_until_schema_migration(monkeypatch):
    import pytest
    import app.mcp as mcp

    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_KEY", "test-key")

    def fake_supabase_request(method, table, **kwargs):
        selected_columns = kwargs["params"]["select"]
        if "stt_model" in selected_columns:
            raise ValueError("column user_preferences.stt_model does not exist")
        if "tts_rate" in selected_columns:
            raise ValueError("column user_preferences.tts_rate does not exist")
        return [{"speaker_volume": 30, "tts_voice": "azure:en-US-AmberNeural"}]

    monkeypatch.setattr(mcp, "supabase_request", fake_supabase_request)

    assert mcp.get_audio_settings("existing-user") == {
        "speaker_volume": 30,
        "tts_voice": "azure:en-US-AmberNeural",
        "tts_rate": "normal",
        "stt_model": "base.en",
    }
    with pytest.raises(ValueError, match="Apply backend/supabase_schema.sql"):
        mcp.save_audio_settings("existing-user", {"tts_rate": "slow"})
    with pytest.raises(ValueError, match="speech recognition model"):
        mcp.save_audio_settings("existing-user", {"stt_model": "base.en"})


def test_tts_uses_azure_online_voice_and_logs_engine(monkeypatch, caplog):
    import app.main as main

    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("AZURE_SPEECH_KEY", "test-key")
    monkeypatch.setenv("AZURE_SPEECH_REGION", "eastus")
    caplog.set_level("INFO", logger="uvicorn.error")
    monkeypatch.setattr(
        main,
        "get_audio_settings",
        lambda user_id: {
            "speaker_volume": 100,
            "tts_voice": "azure:en-US-AmberNeural",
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
    assert "name='en-US-AmberNeural'" in request_data["content"].decode("utf-8")
    assert "<prosody rate='+20%'>Hello &amp; welcome</prosody>" in request_data["content"].decode("utf-8")
    assert "Hello &amp; welcome" in request_data["content"].decode("utf-8")
    assert "tts_engine=azure" in caplog.text


def test_tts_uses_exact_dragon_voice_without_unsupported_prosody(monkeypatch):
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
            "tts_voice": "azure:en-US-Bree:DragonHDLatestNeural",
            "tts_rate": "fast",
        },
    )
    request_data = {}

    class FakeResponse:
        content = b"\x01\x00\x02\x00"

        def raise_for_status(self):
            pass

    def fake_post(url, **kwargs):
        request_data.update(kwargs)
        return FakeResponse()

    monkeypatch.setattr(main.httpx, "post", fake_post)
    response = client.post("/tts", json={"text": "Hello"})

    assert response.status_code == 200
    ssml = request_data["content"].decode("utf-8")
    assert "name='en-US-Bree:DragonHDLatestNeural'" in ssml
    assert "<prosody" not in ssml
    assert ">Hello</voice>" in ssml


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
    assert "web access token" in response.json()["detail"]


def test_tts_uses_saved_piper_voice(monkeypatch):
    used_voices = []
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setattr(
        "app.main.get_audio_settings",
        lambda user_id: {
            "speaker_volume": 100,
            "tts_voice": "en_US-hfc_male-medium.onnx",
        },
    )

    def fake_synthesize(text, voice_name, speech_rate):
        used_voices.append(voice_name)
        return b"\x01\x00"

    monkeypatch.setattr("app.main.synthesize_speech_pcm", fake_synthesize)
    response = client.post("/tts", json={"text": "Hello Kasarita"})

    assert response.status_code == 200
    assert used_voices == ["en_US-hfc_male-medium.onnx"]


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
    monkeypatch.setattr(
        main,
        "device_sessions",
        {
            "esp32-s3": {
                "user": {"id": "rfid-user", "email": None, "name": "RFID User"},
                "chip_uid": "A1A1A1A1",
                "last_activity_at": main.time.time(),
            }
        },
    )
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
        headers={
            "X-Device-Token": "test-device-token",
            "X-Device-Id": "esp32-s3",
        },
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


def test_authenticated_voice_websocket_streams_audio_and_logs_escaped_transcript(
    monkeypatch,
    caplog,
):
    import app.main as main

    transcript = "How do I organize a long project?\nPlease help."
    answer = "Start by listing the milestones. Then break each one into small tasks."
    audio = b"\x01\x00" * 3000
    monkeypatch.setenv("KASARITA_DEVICE_TOKEN", "test-device-token")
    monkeypatch.setattr(
        main,
        "device_sessions",
        {
            "esp32-s3": {
                "user": {"id": "voice-user", "email": None, "name": "Voice User"},
                "chip_uid": "A1A1A1A1",
                "last_activity_at": main.time.time(),
            }
        },
    )
    transcribed_models = []

    def transcribe(audio_bytes, model):
        transcribed_models.append(model)
        return transcript

    monkeypatch.setattr(main, "transcribe_pcm", transcribe)
    monkeypatch.setattr(
        main,
        "get_audio_settings",
        lambda _: {
            "speaker_volume": 100,
            "tts_voice": "en_US-hfc_female-medium.onnx",
            "tts_rate": "normal",
            "stt_model": "base.en",
        },
    )
    monkeypatch.setattr(main, "synthesize_speech_pcm", lambda *_: audio)
    broadcasts = []

    async def capture_broadcast(payload):
        broadcasts.append(payload)

    monkeypatch.setattr(main.manager, "broadcast", capture_broadcast)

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
        headers={
            "X-Device-Token": "test-device-token",
            "X-Device-Id": "esp32-s3",
        },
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
    assert transcribed_models == ["base.en"]
    assert "voice_request id=voice-test-1" in caplog.text
    assert "stt_ms=" in caplog.text
    assert "ai_ms=25" in caplog.text
    assert "stt_engine=base.en" in caplog.text
    assert "tts_engine=piper" in caplog.text
    assert f"transcript={transcript!r}" in caplog.text
    assert answer not in caplog.text
    assert broadcasts == [{
        "event_id": "voice-test-1",
        "reply": answer,
        "transcript": transcript,
        "status": "answered",
        "tool": None,
        "source": "esp32",
        "device_id": "esp32-s3",
    }]


def test_voice_websocket_rejects_unauthenticated_connections(monkeypatch):
    monkeypatch.delenv("KASARITA_DEVICE_TOKEN", raising=False)
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)

    with pytest.raises(WebSocketDisconnect) as disconnected:
        with client.websocket_connect("/ws/voice"):
            pass

    assert disconnected.value.code == 1008


def test_audio_endpoint_logs_request_timings_without_transcript(monkeypatch, caplog):
    monkeypatch.setattr("app.main.transcribe_pcm", lambda audio_bytes, *args: None)
    caplog.set_level("INFO", logger="uvicorn.error")
    response = client.post(
        "/audio",
        content=b"\x00\x00\x01\x00",
        headers={
            "Content-Type": "audio/pcm",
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
        "device_id": "unknown",
    }
    assert caplog.text.count("voice_request id=audio-test-1") == 1
    assert "stt_ms=" in caplog.text
    assert "ai_ms=0" in caplog.text
    assert "transcript" not in caplog.text


def test_http_fallback_logs_one_combined_voice_timing(monkeypatch, caplog):
    import app.main as main

    request_id = "http-fallback-test-1"
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setattr(main, "current_user", lambda request: {"id": "student-1"})
    transcribed_models = []

    def transcribe(audio_bytes, model):
        transcribed_models.append(model)
        return "spoken prompt"

    monkeypatch.setattr(main, "transcribe_pcm", transcribe)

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
            "stt_model": "small.en",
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
    assert "tts_engine=piper" in caplog.text
    assert transcribed_models == ["small.en"]
    assert "stt_engine=small.en" in caplog.text
    assert "transcript='spoken prompt'" in caplog.text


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
    monkeypatch.setattr(main, "transcribe_pcm", lambda audio_bytes, *args: "Save this as a voice note: Review plant cells.")

    response = client.post(
        "/audio",
        content=b"\x00\x00\x01\x00",
        headers={"Content-Type": "audio/pcm"},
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
    monkeypatch.setattr(main, "transcribe_pcm", lambda audio_bytes, *args: "show my tasks")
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
    note = save_voice_note("student-1", "What is artificial intelligence?")
    monkeypatch.setattr(main, "current_user", lambda request: {"id": "student-1"})

    async def fake_completion(system_prompt, transcript, max_tokens=1200):
        assert transcript == note["transcript"]
        assert "direct question" in system_prompt
        assert "blank line" in system_prompt
        assert "number each self-test question" in system_prompt
        return (
            "```markdown\n"
            "## . Plant Cell Reviewer\n"
            "Definition:\n"
            "A plant cell is a eukaryotic cell.\n"
            "Key Points:\n"
            "- **Chloroplasts** support photosynthesis.\n"
            "Self-Test:\n"
            "1. What do chloroplasts do?\n"
            "   Answer: They support photosynthesis.\n"
            "```"
        )

    monkeypatch.setattr(main, "_generate_voice_note_content", fake_completion)
    response = client.post(f"/voice-notes/{note['id']}/reviewer")

    assert response.status_code == 200
    reviewer = response.json()["reviewer"]
    assert reviewer.startswith("Plant Cell Reviewer")
    assert "\n\nDefinition:\n" in reviewer
    assert "\n\nKey Points:\n• Chloroplasts support photosynthesis." in reviewer
    assert "\n\nSelf-Test:\n1. What do chloroplasts do?\nAnswer: They support photosynthesis." in reviewer
    assert "##" not in reviewer
    assert "**" not in reviewer
    assert "```" not in reviewer


def test_voice_note_transcript_update_is_user_scoped(tmp_path, monkeypatch):
    import app.main as main
    from app.mcp import get_voice_note, save_voice_note

    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "voice-note-update.db"))
    note = save_voice_note("student-1", "Original transcript")
    monkeypatch.setattr(main, "current_user", lambda request: {"id": "student-1"})

    updated = client.patch(
        f"/voice-notes/{note['id']}",
        json={"transcript": "  Updated transcript  "},
    )

    assert updated.status_code == 200
    assert updated.json()["note"]["transcript"] == "Updated transcript"
    assert get_voice_note("student-1", note["id"])["transcript"] == "Updated transcript"

    monkeypatch.setattr(main, "current_user", lambda request: {"id": "student-2"})
    denied = client.patch(
        f"/voice-notes/{note['id']}",
        json={"transcript": "Not allowed"},
    )

    assert denied.status_code == 404


def test_individual_memory_message_delete_is_session_and_user_scoped(tmp_path, monkeypatch):
    import app.main as main
    from app.mcp import add_memory_message, get_memory_messages

    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "memory-message-delete.db"))
    message = add_memory_message("student-1", "assistant", "A saved reply", user_id="student-1")
    monkeypatch.setattr(main, "current_user", lambda request: {"id": "student-1"})

    deleted = client.delete(
        f"/memory/{message['id']}",
        params={"session_id": "student-1"},
    )

    assert deleted.status_code == 200
    assert get_memory_messages("student-1", user_id="student-1") == []

    other_user_message = add_memory_message(
        "student-1",
        "user",
        "Private question",
        user_id="student-1",
    )
    monkeypatch.setattr(main, "current_user", lambda request: {"id": "student-2"})
    denied = client.delete(
        f"/memory/{other_user_message['id']}",
        params={"session_id": "student-1"},
    )
    assert denied.status_code == 404
    assert len(get_memory_messages("student-1", user_id="student-1")) == 1

    local_message = add_memory_message("local-session", "assistant", "Local reply")
    monkeypatch.setattr(main, "current_user", lambda request: {"id": "local-user"})
    wrong_session = client.delete(
        f"/memory/{local_message['id']}",
        params={"session_id": "another-session"},
    )
    assert wrong_session.status_code == 404

    deleted_local_message = client.delete(
        f"/memory/{local_message['id']}",
        params={"session_id": "local-session"},
    )
    assert deleted_local_message.status_code == 200

def test_audio_endpoint_returns_ai_answer(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr("app.main.transcribe_pcm", lambda audio_bytes, *args: "How do Python loops work?")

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
        "get_progress_summary",
        "get_voice_notes",
        "save_voice_note",
        "complete_task",
        "delete_task",
        "create_reminder",
        "get_schedule",
        "search_reminders",
        "complete_reminder",
        "delete_reminder",
        "start_study_session",
        "pause_study_session",
        "resume_study_session",
        "stop_study_session",
        "get_study_stats",
        "get_task_stats",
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

    update_response = client.put(
        f"/reminders/{reminder['id']}",
        json={"title": "Call Mom after class", "remind_at": "2030-11-11T10:15:00"},
    )
    assert update_response.status_code == 200
    assert update_response.json()["reminder"]["title"] == "Call Mom after class"
    assert update_response.json()["reminder"]["remind_at"] == "2030-11-11T02:15:00+00:00"

    complete_response = client.patch(f"/reminders/{reminder['id']}")
    assert complete_response.json()["status"] == "ok"
    assert complete_response.json()["reminder"]["status"] == "completed"
    assert client.get("/reminders").json()["reminders"][0]["status"] == "completed"

    delete_response = client.delete(f"/reminders/{reminder['id']}")
    assert delete_response.json()["status"] == "ok"
    assert client.get("/reminders").json()["reminders"] == []

    date_only_response = client.post(
        "/reminders",
        json={"title": "Review notes", "remind_at": "2030-11-12"},
    )
    assert date_only_response.json()["reminder"]["remind_at"] == "2030-11-12"


def test_device_status_only_reports_an_active_rfid_user_for_the_current_account(monkeypatch):
    from app import main

    monkeypatch.setattr(main, "current_user", lambda request: {"id": "student-a"})
    monkeypatch.setattr(main, "device_sessions", {
        "esp32-s3": {
            "user": {"id": "student-a", "name": "Student A"},
            "chip_uid": "A1A1",
            "last_activity_at": main.time.time(),
        }
    })

    assert client.get("/device/status").json()["connected"] is True

    monkeypatch.setattr(main, "current_user", lambda request: {"id": "student-b"})
    assert client.get("/device/status").json()["connected"] is False

    monkeypatch.setattr(main, "current_user", lambda request: {"id": "student-a"})
    main.device_sessions["esp32-s3"]["last_activity_at"] -= 301
    assert client.get("/device/status").json()["connected"] is False
    assert "esp32-s3" not in main.device_sessions


def test_browser_push_subscription_sends_once_and_honors_preferences(tmp_path, monkeypatch):
    from app import main

    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "push.db"))
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "test-private-key")
    monkeypatch.setattr(main, "current_user", lambda request: {"id": "push-user"})
    delivered = []
    vapid_claims = []

    def fake_webpush(**kwargs):
        delivered.append(json.loads(kwargs["data"]))
        vapid_claims.append(kwargs["vapid_claims"])

    monkeypatch.setattr(main, "webpush", fake_webpush)

    subscription = {
        "endpoint": "https://fcm.googleapis.com/fcm/send/test-subscription",
        "keys": {"p256dh": "public-key", "auth": "auth-secret"},
    }
    registered = client.post(
        "/notifications/push-subscriptions",
        json={"subscription": subscription},
    )
    assert registered.status_code == 200

    notification = {
        "type": "study",
        "title": "Study complete",
        "message": "Math · 25 minutes",
        "source_key": "study-session-1",
    }
    first = client.post("/notifications/push", json=notification)
    duplicate = client.post("/notifications/push", json=notification)
    assert first.json()["delivered"] == 1
    assert duplicate.json()["delivered"] == 0
    assert len(delivered) == 1
    assert vapid_claims[0]["aud"] == "https://fcm.googleapis.com"

    preferences = client.put(
        "/notifications/preferences",
        json={"enabled": True, "task": True, "reminder": True, "study": False, "reward": True},
    )
    assert preferences.status_code == 200
    notification["source_key"] = "study-session-2"
    disabled = client.post("/notifications/push", json=notification)
    assert disabled.json()["delivered"] == 0


def test_reminder_due_check_respects_optional_time():
    from datetime import date, datetime, timezone
    from app.main import _push_value_is_due

    before_due_time = datetime(2030, 11, 10, 1, 29, 59, tzinfo=timezone.utc)
    at_due_time = datetime(2030, 11, 10, 1, 30, tzinfo=timezone.utc)
    today = date(2030, 11, 10)

    assert not _push_value_is_due("2030-11-10T09:30:00+08:00", before_due_time, today)
    assert not _push_value_is_due("2030-11-10T09:30:00", before_due_time, today)
    assert _push_value_is_due("2030-11-10T09:30:00+08:00", at_due_time, today)
    assert _push_value_is_due("2030-11-10", before_due_time, today)
    assert not _push_value_is_due("2030-11-11", before_due_time, today)


def test_supabase_push_delivery_unwraps_subscription_record(monkeypatch):
    from app import main

    user_id = "12345678-1234-1234-1234-123456789abc"
    subscription = {
        "endpoint": "https://fcm.googleapis.com/fcm/send/supabase-subscription",
        "keys": {"p256dh": "public-key", "auth": "auth-secret"},
    }
    monkeypatch.setattr(main, "use_supabase", lambda: True)
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "test-private-key")
    requests = []

    def fake_supabase_request(method, table, **kwargs):
        requests.append((method, table))
        if table == "push_preferences":
            return []
        if table == "push_subscriptions":
            return [{"subscription": subscription}]
        if table == "push_notification_deliveries" and method == "GET":
            return []
        if table == "push_notification_deliveries" and method == "POST":
            return []
        raise AssertionError(f"Unexpected Supabase request: {method} {table}")

    monkeypatch.setattr(main.mcp_module, "supabase_request", fake_supabase_request)
    delivered = []
    monkeypatch.setattr(main, "webpush", lambda **kwargs: delivered.append(kwargs["subscription_info"]))

    result = main._deliver_push_notification(
        user_id,
        {"type": "study", "title": "Session complete", "message": "Test"},
        "study-session-test",
    )

    assert result == (1, 0)
    assert delivered == [subscription]
    assert requests == [
        ("GET", "push_preferences"),
        ("GET", "push_subscriptions"),
        ("GET", "push_notification_deliveries"),
        ("POST", "push_notification_deliveries"),
    ]


def test_background_push_skips_unowned_supabase_reminders_and_tasks(monkeypatch):
    from app import main

    monkeypatch.setattr(main, "use_supabase", lambda: True)
    monkeypatch.setattr(main, "_open_unpaused_study_sessions", lambda: [])
    requests = []

    def fake_supabase_request(method, table, **kwargs):
        requests.append((table, kwargs.get("params", {})))
        if table == "reminders":
            return [{
                "id": "unowned-reminder",
                "user_id": None,
                "title": "Unowned reminder",
                "remind_at": "2000-01-01",
                "status": "pending",
            }]
        if table == "tasks":
            return [{
                "id": "unowned-task",
                "user_id": None,
                "title": "Unowned task",
                "due_date": "2000-01-01",
                "status": "pending",
            }]
        raise AssertionError(f"Unexpected Supabase request for {table}")

    monkeypatch.setattr(main.mcp_module, "supabase_request", fake_supabase_request)

    main.push_due_notifications()

    assert [table for table, _ in requests] == ["reminders", "tasks"]
    assert all(params["user_id"] == "not.is.null" for _, params in requests)


def test_background_push_delivers_due_reminders_only_once(tmp_path, monkeypatch):
    from app import main

    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "scheduled-push.db"))
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "test-private-key")
    monkeypatch.setattr(main, "current_user", lambda request: {"id": "push-user"})
    sent = []
    monkeypatch.setattr(main, "webpush", lambda **kwargs: sent.append(json.loads(kwargs["data"])))
    client.post(
        "/notifications/push-subscriptions",
        json={"subscription": {
            "endpoint": "https://fcm.googleapis.com/fcm/send/scheduled",
            "keys": {"p256dh": "public-key", "auth": "auth-secret"},
        }},
    )
    reminder_response = client.post(
        "/reminders",
        json={"title": "Review notes", "remind_at": "2000-01-01T09:00:00"},
    )
    assert reminder_response.status_code == 200

    main.push_due_notifications()
    main.push_due_notifications()

    assert len(sent) == 1
    assert sent[0]["title"] == "Reminder due"


def test_background_push_completes_expired_study_sessions_once(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app import main, mcp

    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "study-push.db"))
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "test-private-key")
    monkeypatch.setattr(main, "current_user", lambda request: {"id": "push-user"})
    sent = []
    monkeypatch.setattr(main, "webpush", lambda **kwargs: sent.append(json.loads(kwargs["data"])))

    client.post(
        "/notifications/push-subscriptions",
        json={"subscription": {
            "endpoint": "https://fcm.googleapis.com/fcm/send/study-session",
            "keys": {"p256dh": "public-key", "auth": "auth-secret"},
        }},
    )
    subject = mcp.create_subject("push-user", "Math")
    session = mcp.start_study_session("push-user", subject["id"], duration_minutes=1)
    expired_started_at = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
    with mcp.connect() as connection:
        connection.execute(
            "UPDATE study_sessions SET started_at = ? WHERE id = ?",
            (expired_started_at, session["id"]),
        )

    main.push_due_notifications()
    main.push_due_notifications()

    assert len(sent) == 1
    assert sent[0]["type"] == "study"
    assert sent[0]["title"] == "Study session complete"
    assert sent[0]["key"] == f"study-session-complete:{session['id']}"
    completed = mcp.get_study_session("push-user", session["id"])
    assert completed["ended_at"] is not None
    assert completed["minutes"] == 1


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
    monkeypatch.setattr("app.main.transcribe_pcm", lambda audio_bytes, *args: "add Math task Math homework tomorrow")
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
    monkeypatch.setattr("app.main.transcribe_pcm", lambda audio_bytes, *args: "add Math task Math homework")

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
        lambda audio_bytes, *args: "set up Math review tasks for programming languages on November 15, 2026",
    )

    response = client.post(
        "/audio",
        content=b"\x00\x00\x01\x00",
        headers={"Content-Type": "audio/pcm"},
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
    assert interpret_command("remind me to take a bath at 9:50") == (
        "create_reminder",
        {"title": "take a bath", "remind_at": "2026-11-10T09:50:00"},
    )
    assert interpret_command("remind me to eat today this 10:50 am") == (
        "create_reminder",
        {"title": "eat", "remind_at": "2026-11-10T10:50:00"},
    )
    assert interpret_command("remind me to take a bath at 9:50 on November 12, 2026") == (
        "create_reminder",
        {"title": "take a bath", "remind_at": "2026-11-12T09:50:00"},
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


def test_reminder_time_phrases_use_today_or_their_specified_date(tmp_path, monkeypatch):
    from datetime import date
    from app import mcp

    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    monkeypatch.setenv("KASARITA_DB_PATH", str(tmp_path / "reminder-times.db"))
    monkeypatch.setattr(mcp, "manila_today", lambda now=None: date(2030, 11, 10))

    time_only = mcp.create_reminder("take a bath at 9:50")
    assert time_only["title"] == "take a bath"
    assert time_only["remind_at"] == "2030-11-10T01:50:00+00:00"

    specified_date = mcp.create_reminder("take a bath on 2030-11-12 at 9:50")
    assert specified_date["title"] == "take a bath"
    assert specified_date["remind_at"] == "2030-11-12T01:50:00+00:00"

    time_argument = mcp.create_reminder("take a bath", "9:50")
    assert time_argument["remind_at"] == "2030-11-10T01:50:00+00:00"

    date_only = mcp.create_reminder("take a bath", "2030-11-12")
    assert date_only["remind_at"] == "2030-11-12"

    spoken = mcp.create_reminder("eat today this 10:50 am")
    assert spoken["title"] == "eat"
    assert spoken["remind_at"] == "2030-11-10T02:50:00+00:00"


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
    monkeypatch.setattr("app.main.transcribe_pcm", lambda audio_bytes, *args: "How do Python loops work?")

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
    monkeypatch.setattr("app.main.transcribe_pcm", lambda audio_bytes, *args: "new Math task Read documentation tomorrow")
    res1 = client.post("/audio", content=b"\x00\x00\x01\x00", headers={"Content-Type": "audio/pcm"})
    assert res1.json()["status"] == "action_completed"
    assert res1.json()["action"]["tool"] == "create_task"
    assert res1.json()["action"]["result"]["title"] == "Read documentation"
    from app.mcp import resolve_calendar_date
    assert res1.json()["action"]["result"]["due_date"] == resolve_calendar_date("tomorrow")

    # 2. Add a task to prefix
    monkeypatch.setattr("app.main.transcribe_pcm", lambda audio_bytes, *args: "add Math task study embedded systems")
    res2 = client.post("/audio", content=b"\x00\x00\x01\x00", headers={"Content-Type": "audio/pcm"})
    assert res2.json()["status"] == "action_completed"
    assert res2.json()["action"]["result"]["title"] == "Study embedded systems"

    # 3. List tasks
    monkeypatch.setattr("app.main.transcribe_pcm", lambda audio_bytes, *args: "show tasks")
    res3 = client.post("/audio", content=b"\x00\x00\x01\x00", headers={"Content-Type": "audio/pcm"})
    assert res3.json()["status"] == "action_completed"
    assert res3.json()["action"]["tool"] == "get_tasks"

    # 5. Punctuated transcript from Whisper (e.g. comma after task)
    monkeypatch.setattr("app.main.transcribe_pcm", lambda audio_bytes, *args: "Add Math finish embedded systems lab.")
    res5 = client.post("/audio", content=b"\x00\x00\x01\x00", headers={"Content-Type": "audio/pcm"})
    assert res5.json()["status"] == "action_completed"
    assert res5.json()["action"]["tool"] == "create_task"
    assert res5.json()["action"]["result"]["title"] == "Finish embedded systems lab"
