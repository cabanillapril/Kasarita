# Kasarita Backend

## Run locally

```bash
cd backend
python -m venv .venv
source .venv/bin/activate  # on Windows use .venv\Scripts\activate
pip install -r requirements.txt
python -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

## Endpoints

Set `OPENAI_API_KEY` in a local `.env` file to enable AI tutoring. Do not commit that file. The default SQLite database is stored at `backend/data/kasarita.db`.

## ESP32 text-to-speech

Kasarita uses Piper locally to synthesize replies for the ESP32 speaker. HFC Female is the default voice; Amy and Lessac are also available in the Settings page when their model files are installed. Install backend requirements, then download the default voice if it is not already present:

```powershell
python -m pip install -r requirements.txt
python -m piper.download_voices en_US-hfc_female-medium --download-dir models
```

Set `PIPER_MODEL=models/en_US-hfc_female-medium.onnx` in `backend/.env` as the local fallback. Keep each model and its `.onnx.json` configuration together. Voice files are intentionally excluded from Git. The [HFC Female voice model card](https://huggingface.co/rhasspy/piper-voices/tree/v1.0.0/en/en_US/hfc_female/medium) lists the CC BY-NC-SA 4.0 license, which requires attribution and share-alike licensing and restricts commercial use.

The backend exposes `POST /tts` with `{"text":"Hello"}` and responds with mono, 16-bit PCM at 16 kHz for the ESP32. The ESP32 plays replies through its MAX98357A speaker; the OLED and serial output remain available if speech synthesis is unavailable.

At startup, the ESP32 sends `{"text":"boot","device_id":"esp32-s3"}` to `/chat` as a connectivity check. The backend responds immediately without invoking the AI tutor.

To use Supabase as the sole application data store, set `SUPABASE_URL` and `SUPABASE_KEY` in `.env`, then run `supabase_schema.sql` in the Supabase SQL editor. When both values are present, the backend does not initialize SQLite or fall back to it if Supabase is unavailable; errors are returned so outages are visible. SQLite is used only when both Supabase variables are absent.

For subjects, tasks, XP, and persistent study sessions, apply the migrations in order as listed in [migrations/migration.md](migrations/migration.md). Apply the XP-source migration only after its approval. Migration 001 uses PostgreSQL 15+ syntax.

Run the updated `supabase_schema.sql` to add the task `subject` column and reminder `status` column. Reminder creation remains compatible with an older reminders table that lacks `status`; completion and deletion still require the updated schema.

The web Settings page saves the ESP32 speaker volume and assistant voice per user. The backend applies the saved TTS voice and volume to each ESP32 request. Run the updated `supabase_schema.sql` to add these fields when using Supabase.

Local Faster-Whisper remains the default for speech recognition and keeps recordings on the backend. It uses the `small.en` model on CPU with int8 computation by default, which may improve English transcription accuracy over `base.en` at the cost of more CPU use and latency. The model is downloaded and cached on first use. Set `WHISPER_MODEL=base.en` in `backend/.env` to use the smaller, faster model instead. The Assistant Voice dropdown offers local Piper voices and optional Azure neural voices. Speaking Speed applies to both Piper and Azure; faster Piper speech is shorter but may sound less natural. To enable Azure voices, create an Azure Speech resource on the Free (F0) tier and configure its `AZURE_SPEECH_KEY` and `AZURE_SPEECH_REGION` in `backend/.env`. Azure F0 includes 0.5 million neural text-to-speech characters per month. Azure receives assistant reply text when an online voice is selected. Do not put the Azure key in frontend code or commit `.env`. See [Azure Speech pricing](https://azure.microsoft.com/en-us/pricing/details/speech/) for current quotas.

Backend logs report ESP32 audio upload, STT, and TTS start/completion, elapsed time, and byte counts where relevant. Spoken text and audio contents are not logged.

On Windows, preload the model from the `backend` directory before testing voice requests so its first download does not make the ESP32 wait for a response:

```powershell
.\.venv\Scripts\python.exe -c "from faster_whisper import WhisperModel; WhisperModel('small.en', device='cpu', compute_type='int8'); print('small.en ready')"
```

The first run downloads and caches the model; subsequent backend runs load it from the local cache.

For Supabase-backed per-user volume, the ESP32 must authenticate as the same account. PlatformIO reads `KASARITA_DEVICE_TOKEN` from the build environment or `backend/.env` and includes it in firmware requests so the backend can associate the device with the RFID user. Build and upload the firmware once after configuring this token; later volume changes in Settings apply without another upload. The token is embedded in the firmware binary, so keep that binary private. Tap an enrolled RFID card before asking the ESP32 to speak; otherwise the backend rejects the TTS request instead of silently using the default local volume.

## ESP32 voice notes

To save a transcript, hold the ESP32 button and say **“Save this as a voice note”** followed by the text. Ordinary voice commands are not archived, and the backend saves the transcript rather than the original audio. In the AI Companion, click the Voice Notes icon at the top to review or download the `.txt` transcript, extract suggested tasks (each task must be approved before it is added), or generate and download a study reviewer. Task extraction and reviewer generation require `OPENAI_API_KEY`. For Supabase, run the updated `supabase_schema.sql` to create the account-scoped `voice_notes` table and row-level security policy.

- GET /health
- POST /chat
- POST /ask
- GET /voice-notes
- DELETE /voice-notes/{note_id}
- POST /voice-notes/{note_id}/tasks
- POST /voice-notes/{note_id}/reviewer
- GET /mcp/tools
- POST /mcp/call
- WS /ws

## Task and reminder dates

Task and reminder commands accept spoken dates such as "today", "tomorrow", "on Thursday", or "due on November 10". Calendar dates are resolved using Asia/Manila and stored as `YYYY-MM-DD`; a month/day without a year uses the next occurrence, and a weekday always means the next occurrence (not today).

For example, say "Add task: Finish the report due on November 10" or "Remind me to call Mom on Thursday". Task dates can also be normalized through `PATCH /tasks/{task_id}` by setting `due_date`.
