# Database migrations

Apply migrations to Supabase in numerical order. The project owner reports that migrations 001–003 have been applied to the project's Supabase database; this status has not been independently checked against the live database. Confirm whether migration 004 has been applied before applying 005.

| Number | File | Purpose | Status |
|---|---|---|---|
| 001 | `001_study_core.sql` | Adds subjects, task subject/notes fields, study sessions, and initial XP event storage. | Applied |
| 002 | `002_xp_sources.sql` | Makes XP awards source-idempotent, carries legacy XP forward once, and stores per-user streak, quest, and achievement progress. | Applied (reported) |
| 003 | `003_study_session_timer_state.sql` | Persists session duration and pause state; synchronizes task subject labels after a subject rename. | Applied (reported) |
| 004 | `004_azure_speech_stt.sql` | Adds Azure Speech-to-Text and migrates legacy Sherpa selections. | Verify in the target database |
| 005 | `005_remove_sherpa_stt.sql` | Replaces any remaining Sherpa selections with `base.en` and removes Sherpa from allowed STT values. | Apply after 004 |
| 006 | `006_pomodoro_mode.sql` | Persists whether a study session uses the Pomodoro cycle. | Apply after 005 |
| 007 | `007_web_push_notifications.sql` | Stores account-scoped browser push subscriptions, preferences, and delivery deduplication. | Apply after 006 |

## Migration 001: study core

This migration establishes the study data model:

- Creates per-user subjects with unique names and archive support.
- Adds task notes and a subject reference. A database trigger links existing and future tasks to their owner's subject, and prevents linking a task to another user's subject.
- Creates study sessions tied to a user's subject and optional task. It permits only one open session per user and stores the source (`web`, `voice`, or `device`) and active study minutes.
- Creates the initial XP event ledger with one event per user and reward source. Database triggers award XP for completed tasks and ended sessions.
- Enables row-level security: users can manage their own subjects and read their own sessions and XP events; backend service operations perform session and XP writes.

## Migration 002: XP and gamification

This migration changes XP and gamification to be owned by the backend and isolated by authenticated user:

- All totals and rewards are associated with the authenticated user's ID. Clients cannot supply another user's ID or overwrite XP, streaks, achievements, or quests.
- XP events are unique by user, source type, and source ID. Source IDs are the task ID, session UUID, quest ID plus its period key, achievement ID, and `v1` for the one-time legacy XP import.
- Existing task and session reward events are converted to zero-value claims so those completed items cannot award XP again. Each user's prior `study_progress.xp` is imported once as the `legacy` / `v1` event.
- Completing a task awards 10 XP, up to 150 task XP per user per Asia/Manila calendar day.
- A session awards XP only after at least 10 active minutes; the session reward is 25 plus half the completed minutes, rounded down. Paused time is excluded.
- Streaks are calculated per user using Asia/Manila dates and eligible sessions. Daily and weekly quest progress uses Manila calendar periods. The current server-verifiable quests are: complete 2 tasks today, study 25 minutes today, and complete 5 tasks this week.
- Deep Focus requires one session with at least 30 active minutes. Achievement rewards are recorded once per user.
- For sessions started on a shared ESP32, the stored session owner receives the reward even if another user taps a card before the session is stopped.

The backend and frontend changes are covered by local tests/builds. The project owner reports migrations 001–003 have been applied to Supabase; for any other environment, confirm the prior migration is present before applying the next one.

Do not run a migration against a database where the previous migration in this list has not been applied.

## Application feature: unified conversation routing

This feature is application code, not database migration 004. It routes typed chat, audio, and ESP32 conversation input through the same assistant tool catalog and execution path. Tool arguments are validated against strict schemas, task lookups are scoped to the authenticated user, ambiguous task matches ask for clarification, and conversational task deletion requires an explicit confirmation.

The assistant can access or change the following authenticated user's app data:

- **Tasks:** Create tasks with a title, existing subject, due date, priority, and notes; list tasks; complete a task; and delete a task after confirmation. Ambiguous task matches require clarification. Editing an existing task through chat is not supported.
- **Reminders:** Create, list, complete, and delete reminders.
- **Study sessions:** Start, pause, resume, and stop a session for an existing subject.
- **Study analytics:** Report saved completed-session minutes and session counts for today, this week, or all time. Weekly totals use the same Asia/Manila server calculation in chat and on the Progress page.
- **Due soon:** List incomplete tasks due within a requested number of days (up to 30).
- **Subjects:** List active subjects. The assistant does not create, rename, or archive subjects.

The ESP32 and web app synchronize the open session from the backend. The ESP32 renders the countdown in large bubble-style digits, with the subject beneath it and scrolling when it wraps to more than two lines. In timer state, a short button click pauses/resumes and a 1.5-second long press stops the session and returns to idle. Timer completion returns the device to idle and plays its completion tone. The web app refreshes the open session periodically so timer changes from the ESP32 appear there as well.

The assistant does not currently have tools for XP/achievement analytics or exam creation; `create_exam` is deferred until Prompt 6 defines the exam model and behavior. When AI is unavailable, the limited phrase fallback handles straightforward English and Taglish commands; its 70-case test set currently passes 100%. The fallback does not create tasks from general statements such as “I need to understand recursion.” This feature does not change SQL migration numbering or the status of migrations 001–003.
