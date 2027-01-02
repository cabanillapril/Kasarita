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

For Pomodoro cycles and background browser push, apply migrations 006 and 007 after the preceding migrations. Configure `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, and `VAPID_SUBJECT` in `backend/.env` for local development or in the backend environment for deployment; the API loads the local file relative to `backend/app/main.py`. Restart the API after changing these values. Browser push requires HTTPS (except localhost); students enable permission and subscribe per device in Settings. The running backend checks due reminders, task dates, and expired unpaused study sessions about once a minute; it completes expired sessions and sends study completion alerts even when the app is closed. Immediate study/reward alerts are also pushed when generated in the app. The Web Notifications API cannot force a sound: `silent: false` allows the browser/operating system's notification sound, while the app can request vibration on supported devices.

Run the updated `supabase_schema.sql` to add the task `subject` column and reminder `status` column. Reminder creation remains compatible with an older reminders table that lacks `status`; completion and deletion still require the updated schema.

The web Settings page saves the ESP32 speaker volume and assistant voice per user. The backend applies the saved TTS voice and volume to each ESP32 request. Run the updated `supabase_schema.sql` to add these fields when using Supabase.

The default English speech recognizer is Whisper `base.en`. The `small.en` and `base.en` Whisper models run on the backend CPU; the ESP32 firmware and CMake configuration are unchanged. The current ESP32 protocol uploads the complete recording before recognition starts.

Install the backend requirements before starting the server. In Settings under Voice Controls, each user can select Whisper `small.en` or `base.en` for ESP32 speech recognition; `base.en` is the default for new or unconfigured preferences. Existing Sherpa selections are migrated to `base.en`. Whisper downloads its selected model into the backend machine's model cache the first time it is used. Local SQLite databases are migrated automatically; when using Supabase, apply `supabase_schema.sql` to add the `stt_model` preference column. The Assistant Voice dropdown offers local Piper voices and optional Azure neural voices. Speaking Speed applies to both Piper and Azure; faster Piper speech is shorter but may sound less natural. To enable Azure voices, create an Azure Speech resource on the Free (F0) tier and configure its `AZURE_SPEECH_KEY` and `AZURE_SPEECH_REGION` in `backend/.env`. Azure F0 includes 0.5 million neural text-to-speech characters per month. Azure receives assistant reply text when an online voice is selected. Do not put the Azure key in frontend code or commit `.env`. See [Azure Speech pricing](https://azure.microsoft.com/en-us/pricing/details/speech/) for current quotas.

Backend request summaries include the active `stt_engine`, recognized transcript, and STT, AI, TTS, and total durations. Transcripts may contain private speech; audio contents, tokens, and keys are not logged.

Whisper model files download automatically on first use.

```powershell
.\.venv\Scripts\python.exe -c "from faster_whisper import WhisperModel; WhisperModel('small.en', device='cpu', compute_type='int8'); print('small.en ready')"
```

The command above preloads `small.en`; replace it with `base.en` to preload that model instead.

PlatformIO reads `KASARITA_DEVICE_TOKEN` from the build environment or `backend/.env` and includes it with the ESP32 device ID in requests. The backend requires this token and keeps each device's active RFID user separate. Build and upload the firmware once after configuring the token; keep the firmware binary private because it contains the token. Web sign-in remains email/password. Link or unlink an RFID card in web Settings; scanning a card there only captures its UID and does not sign in or sign out the device.

The default PlatformIO target, `esp32-s3-n16r8`, reports RFID scans to Azure. To scan cards from the local web app, build and upload `esp32-s3-n16r8-local`; it reports scans to the local backend at `192.168.137.1:8000`. The PC must be reachable at that address from the ESP32, and the local backend and firmware must use the same `KASARITA_DEVICE_TOKEN`.

The ESP32 remains signed in until the same card is tapped again to sign out or another enrolled card is tapped to switch users. A paused session remains saved when its user signs out or switches cards.

## ESP32 voice notes

To save a transcript, hold the ESP32 button and say **“Save this as a voice note”** followed by the text. Ordinary voice commands are not archived, and the backend saves the transcript rather than the original audio. In the AI Companion, click the Voice Notes icon at the top to review, edit, or download the `.txt` transcript, extract suggested tasks (each task must be approved before it is added), or generate and download a study reviewer. Editing a transcript clears any reviewer and task suggestions generated from its previous text. Chat history also supports deleting individual user and assistant messages. Task extraction and reviewer generation require `OPENAI_API_KEY`. For Supabase, run the updated `supabase_schema.sql` to create the account-scoped `voice_notes` table and row-level security policy.

- GET /health
- POST /chat
- POST /ask
- GET /memory
- DELETE /memory
- DELETE /memory/{message_id}
- GET /voice-notes
- PATCH /voice-notes/{note_id}
- DELETE /voice-notes/{note_id}
- POST /voice-notes/{note_id}/tasks
- POST /voice-notes/{note_id}/reviewer
- GET /mcp/tools
- POST /mcp/call
- WS /ws

## Task and reminder dates

Task and reminder commands accept spoken dates such as "today", "tomorrow", "on Thursday", or "due on November 10". Calendar dates are resolved using Asia/Manila and stored as `YYYY-MM-DD`; a month/day without a year uses the next occurrence, and a weekday always means the next occurrence (not today).

For example, say "Add task: Finish the report due on November 10" or "Remind me to call Mom on Thursday". Task dates can also be normalized through `PATCH /tasks/{task_id}` by setting `due_date`.

## Conversational task, reminder, and analytics queries

Ordinary task lists show unfinished tasks; ask for completed tasks or all tasks to change that scope. Task searches can filter by subject, title or notes text, due date, status, priority, and overdue state. Task and reminder lists are spoken in pages of three items, and "continue" or "give them to me" reads the next page only when results remain. A date-filtered list does not repeat the same date beside every item. Ordinary reminder lists show upcoming, incomplete reminders; ask for overdue, completed, or all reminders to change that scope. For example, ask "Which reminders do I have tomorrow?" or "Mark the water plants reminder done." Natural completion requests can update the matching task or reminder; if both have the same title, the assistant asks which type you mean. Unmatched reminder follow-ups do not keep the assistant stuck asking for a title, and unsupported requests are directed to the web app. Deleting a reminder always requires confirmation.

Voice-note requests can include words from the transcript or a date. Analytics answers stay scoped to the requested area: study-time questions use study-session statistics, task questions use task counts, and XP, streaks, or quests are only included when requested. After a general stats question, reply with "all" to hear study time, task counts, XP, streak, and quests together; multiple scopes such as "streak and quests" can be requested together. Ask explicitly for an overall profile to receive the full overview. Spoken reminder dates and times use Asia/Manila and omit raw timezone offsets.
