# Kasarita Compliance Matrix

**Last updated:** 2026-12-12  
**Scope:** Recent frontend improvements recorded against the requested user experience and task-ordering behavior.

> This matrix tracks implementation against the stated requirements. “Implemented” indicates source-level behavior and focused validation; it is not a claim of external certification or formal standards compliance.

## Summary

| ID                | Area                                | Requirement                                                                                                                        | Status      | Verification                                                                                   |
| ----------------- | ----------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------- | ----------- | ---------------------------------------------------------------------------------------------- |
| UX-TOUR-01        | New-user onboarding                 | Guide users through the application with page-specific steps that spotlight real interface areas.                                  | Implemented | Production frontend build passed; tour definitions and target markers reviewed.                |
| TASK-ORDER-01     | Task prioritization                 | Surface the next task by priority and due date; do not change another task’s status when a task is completed.                      | Implemented | Production frontend build and focused priority/date ordering checks passed.                    |
| NOTIFY-01         | In-app notifications                | Show categorized notifications, allow users to manage notification content and preferences, and persist read/dismiss state.        | Implemented | Production frontend build passed; notification lifecycle and preference behavior reviewed.     |
| TASK-ANALYTICS-01 | Personal task analytics             | Show task metrics and breakdowns for the signed-in user’s own saved tasks.                                                         | Implemented | Production frontend build passed; focused per-user metric calculations checked.                |
| CAPABILITY-01     | Capability transparency             | Inform users that AI replies are text-based and image generation is unavailable.                                                   | Implemented | Production frontend build passed; Chat UI and text-to-speech control reviewed.                 |
| AUDIO-VOICE-01    | Voice controls and spoken responses | Let users choose the assistant voice, provide feedback at the 10-second recording mark, and keep spoken replies clear and natural. | Implemented | Settings voice selector, ESP32 recording status flow, and TTS response guidance reviewed.      |
| AUDIO-NOTES-01    | Voice transcription and reuse       | Let users save ESP32 speech as a text reference and reuse it for task suggestions or a study reviewer.                             | Implemented | Focused backend voice-note tests passed; frontend production build passed.                     |
| CHAT-ATTR-01      | Chat participant identity           | Attribute assistant messages to the system and user messages to the signed-in person.                                              | Implemented | Production frontend build passed; message header rendering reviewed.                           |
| PROFILE-AVATAR-01 | User profile avatar                 | Use the signed-in user’s profile icon/photo in chat and allow an optional profile photo.                                           | Implemented | Production frontend build passed; profile-image lifecycle and account-scoped display reviewed. |

## UX-TOUR-01 — Page-specific walkthrough

### Requirement

New users should be introduced to the system through an interactive tutorial that points to the parts being described. Users should also be able to revisit the walkthrough for an individual page. The tour should not add another item to the sidebar.

### Implementation

- The first signed-in visit starts a guided tour through Dashboard, Tasks, AI Companion, Study Focus, Progress, Analytics, and Settings.
- Each step identifies a real target in the current page. A dimmed backdrop and highlighted target make the described area visible while a nearby callout explains its purpose.
- The tour provides progress, Back, Next, Skip, and Close controls. Targets are scrolled into view and the callout is positioned relative to the target.
- Tour steps follow each page's visible section order and cover all key sections, including Settings audio and privacy controls, Study techniques and subject-time, Progress milestones and quests, and Analytics subject breakdown.
- The AI Companion tour covers the message history, chat composer, Voice Notes control, and Clear Memory control. Clear Memory is disabled when the conversation is empty so it remains a valid tour target.
- A floating question-mark launcher expands to show **Tour this page** on hover or keyboard focus; activating it starts only the current page’s steps.
- Completion is saved per user in browser storage. The new walkthrough uses a versioned completion key so an earlier generic tour does not count as completion of this improved walkthrough.
- No walkthrough entry is added to the sidebar.

### Before and improvement

| Before                                                                                                                                     | Improved behavior                                                                                                                                     |
| ------------------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------- |
| The earlier version showed a general explanatory dialog for each page, without pointing to the actual controls or content being explained. | Each step highlights an actual page section or control, such as the task filters, chat composer, study timer, analytics charts, or settings sections. |
| The tour was a single linear overview; a user could not launch a focused tour of the page they were currently using.                       | Users get the full first-time tour and can later launch a separate page-specific tour from the floating launcher.                                     |
| The first revision added a **Take a tour** item to the sidebar.                                                                            | That sidebar item was removed; page tours are launched outside the navigation menu.                                                                   |

### Evidence

- [Walkthrough.jsx](../frontend/src/components/Walkthrough.jsx#L4) defines the page-specific steps and targets; [the spotlight overlay](../frontend/src/components/Walkthrough.jsx#L158) renders around the resolved target.
- [App.jsx](../frontend/src/App.jsx#L41) starts and remembers the first-time tour; [the page-tour launcher](../frontend/src/App.jsx#L64) selects steps for the current route.
- [styles.css](../frontend/src/styles.css#L2256) styles the dimmed backdrop, spotlight, callout, and launcher.
- `data-tour` target markers are attached to the relevant page content in Dashboard, Tasks, Chat, Study, Progress, Analytics, and Settings.

## TASK-ORDER-01 — Priority and schedule-based next task

### Requirement

Show the next task based on priority and schedule. If tasks share a priority, order them by due date. Completing one task must not automatically change the status of another task.

### Ordering rules

1. Unfinished tasks appear before completed tasks.
2. Among unfinished tasks, priority is ordered **High → Medium → Low**. Legacy or unrecognized values are normalized to Medium.
3. Tasks with equal priority are ordered by earliest due date first.
4. Tasks without a due date follow dated tasks of the same priority.
5. If priority and due date are equal, **In progress** is listed before **To do**; otherwise the existing order is preserved.
6. Completing a task changes only that task’s status. The next task is surfaced by the ordering, not by an automatic status transition.

### Before and improvement

| Before                                                                                                                                                            | Improved behavior                                                                                                                  |
| ----------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------- |
| The Tasks page sorted by status first, so an In-progress task could appear ahead of a higher-priority To-do task. Priority only applied within each status group. | Open tasks are now ranked by priority first, then due date; status is only a final tie-breaker. Completed tasks remain at the end. |
| Tasks with the same priority had no due-date ordering.                                                                                                            | The earliest scheduled task of a given priority is shown first; undated tasks follow dated tasks.                                  |
| The Dashboard showed tasks in stored/insertion order despite labeling the section “Today's Priority Tasks.”                                                       | The Dashboard uses the same ranking and labels the first result **Next up**.                                                       |
| Completing a task did not provide an explicit, deterministic next-task recommendation.                                                                            | The next task is consistently surfaced after task state changes while other task statuses remain unchanged.                        |

### Evidence

- [sortTasksByPriorityAndDueDate](../frontend/src/utils.js#L26) contains the shared ordering rules and returns a sorted copy without mutating the source.
- [Tasks.jsx](../frontend/src/pages/Tasks.jsx#L108) applies the shared ordering after search and filter criteria.
- [Dashboard.jsx](../frontend/src/pages/Dashboard.jsx#L69) applies the same ordering to unfinished tasks; [the first result is identified as Next up](../frontend/src/pages/Dashboard.jsx#L179).

### Verification

- Frontend production build passed after the changes.
- Focused ordering checks verified priority order, due-date order within equal priority, undated task placement, completed-task placement, and that sorting does not mutate the source array.

## NOTIFY-01 — Categorized in-app notifications

### Requirement

Show how notifications are delivered and support managing different kinds of notification content through the interface and user preferences.

### Implementation

- The notification bell opens a categorized inbox with **All**, **Tasks**, **Reminders**, **Study**, and **Rewards** filters, unread counts, timestamps, and category-specific icons.
- Users can mark one notification or all notifications as read, or dismiss individual notifications. Dismissing a due-task/reminder notification records its source so the periodic due check does not recreate it.
- Settings provides a master enable switch and separate controls for task due dates, scheduled reminders, study sessions, and XP/reward alerts.
- Task due alerts are checked immediately and every 60 seconds while the app is open. Saved reminders are checked against their date or datetime. Study start/completion and reward/level-up events are added to the same inbox.
- Notifications, preferences, read state, and dismissed due-notification keys are stored in the signed-in user’s existing local app data. The inbox retains up to 100 notifications.
- Delivery is in-app only while Kasarita is open; this implementation does not provide browser or operating-system push notifications.

### Before and improvement

| Before                                                                                               | Improved behavior                                                                                                         |
| ---------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------- |
| Notification settings were placeholder toggles and did not control categorized notification content. | The master switch and per-category Settings controls now govern task, reminder, study, and reward alerts.                 |
| There was no central inbox for reviewing different notification types or tracking unread items.      | A bell opens a filterable inbox with category labels, unread counts, timestamps, and read/dismiss actions.                |
| Due alerts had no persisted read/dismiss state or duplicate protection.                              | Notification records persist per user, and due-task/reminder alerts are deduplicated and stay dismissed for their source. |

### Evidence

- [store.jsx](../frontend/src/context/store.jsx#L250) applies category preferences and deduplication; [due notification checks](../frontend/src/context/store.jsx#L530) detect due tasks and reminders.
- [NotificationCenter.jsx](../frontend/src/components/NotificationCenter.jsx#L1) provides the categorized inbox and notification actions.
- [Settings.jsx](../frontend/src/pages/Settings.jsx#L277) exposes the master and per-category preferences.
- [App.jsx](../frontend/src/App.jsx#L3) imports and mounts the notification center.

### Verification

- Frontend production build passed after notification implementation.
- Source review confirms preference gating, due-source deduplication, dismissal persistence, per-user state, read controls, and the in-app-only delivery limitation.

## TASK-ANALYTICS-01 — Personal task analytics

### Requirement

Improve Task Analytics so each signed-in user can understand their own task workload and progress without including another account’s tasks.

### Implementation

- Analytics uses only the signed-in user’s `userData.tasks`, and identifies the account the report is for.
- Summary cards show that account’s total, completed, open, overdue, completion-rate, and current completion-streak metrics.
- The page visualizes the same account’s weekly recorded completions, task priority distribution (High, Medium, and Low), status distribution, and subject distribution.
- Analytics uses a compact, unboxed metric strip and a small number of open chart sections with subtle dividers, instead of placing every metric and chart in a separate card.
- Empty states explain when there is no data to display. Subject charts show the six most-used subjects and group any remaining subjects so the chart stays readable.
- Date-only due dates and weekly buckets use the user’s local calendar day to avoid UTC date shifts.

### Before and improvement

| Before                                                                                                                          | Improved behavior                                                                                                            |
| ------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------- |
| Analytics showed total, completed, completion rate, streak, weekly completions, and priority, with no explicit account context. | The report names the account and clearly identifies that its metrics use only its saved tasks.                               |
| Users could not see how many tasks remained open or were overdue.                                                               | Personalized summary cards surface open and overdue work at a glance.                                                        |
| There was no breakdown by task status or subject.                                                                               | New status and subject charts show individual workload patterns, and the priority distribution covers High, Medium, and Low. |
| Empty weekly data still rendered a blank chart, and date buckets were derived using UTC dates.                                  | A no-activity message appears for empty weeks, and date buckets use local calendar dates.                                    |
| Each metric and chart occupied its own framed card, creating a dense grid of boxes.                                             | Metrics now read as a single visual strip; charts share an open report layout with whitespace and subtle separators.         |

### Evidence

- [Analytics.jsx](../frontend/src/pages/Analytics.jsx#L8) reads the signed-in user and their `userData.tasks`, then renders the personal summary and charts.
- [computeStats](../frontend/src/utils.js#L61) calculates status, priority, subject, overdue, weekly, and streak metrics from the supplied user task list.

### Verification

- Production frontend build passed after the analytics changes.
- Focused calculation checks cover account-provided task input, status/priority/subject totals, overdue counts, local weekly buckets, and empty task lists.

## CAPABILITY-01 — AI capability limitations

### Requirement

Clearly communicate relevant system limitations to users, including that AI response content is text-based and the system cannot generate images.

### Implementation

- The AI Companion displays a persistent capability note near the message composer: Kasarita generates text replies only and image generation is unavailable.
- The note distinguishes generated response content from the optional text-to-speech feature, which reads a text reply aloud but does not generate non-text content.
- Assistant messages display a speaker control so users can access the optional text-to-speech playback.

### Before and improvement

| Before                                                                         | Improved behavior                                                                                                                       |
| ------------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------- |
| The Chat page did not explain response-format or image-generation limitations. | A persistent note next to the composer sets expectations before users send a request.                                                   |
| The assistant message included an empty, unlabeled playback button.            | The playback control now displays a speaker icon and has an accessible name; the limitation note clarifies that this is text-to-speech. |

### Evidence

- [Chat.jsx](../frontend/src/pages/Chat.jsx#L3) renders the capability note and the labeled text-to-speech control.
- [sendWebChatMessage](../frontend/src/context/store.jsx#L899) sends user messages as text to the AI service.
- [styles.css](../frontend/src/styles.css#L820) styles the note within the chat composer area.

### Verification

- Production frontend build passed after the capability note was added.
- Source review confirms the stated limitation matches the text-message interface and that text-to-speech is identified as optional playback, not image generation.

## AUDIO-VOICE-01 — Voice controls and clear spoken responses

### Requirement

Let users choose the assistant voice, provide clear feedback when voice recording reaches 10 seconds, and make spoken assistant replies easy to follow.

### Implementation

- Settings provides one **Assistant Voice** dropdown for selecting an available offline or online voice.
- When a recording reaches 10 seconds, the ESP32 briefly displays **10s passed**. If the user keeps holding the button, recording continues and the display changes to **Continuing...**; releasing the button ends recording and sends the captured audio. The prompt is visual feedback, not a spoken yes/no question.
- Assistant replies are guided to use brief conversational English, usually one to three short sentences, natural spoken wording, and complete sentences. TTS input is cleaned of markdown and formatting that would sound unnatural when read aloud.

### Evidence

- [Settings.jsx](../frontend/src/pages/Settings.jsx#L510) exposes the selectable Assistant Voice setting.
- [state_machine.cpp](../src/app/state_machine.cpp#L110) shows the 10-second status and hold-to-continue behavior.
- [main.py](../backend/app/main.py#L53) defines concise, natural spoken-response guidance; [clean_for_speech](../backend/app/mcp.py#L368) removes formatting before TTS.

## CHAT-ATTR-01 — AI Companion participant identity

### Requirement

In the AI Companion, identify Kasarita with the system logo instead of an ESP32 voice/source label, and identify the person asking from the currently signed-in account.

### Implementation

- Assistant messages display the Kasarita brand icon and name.
- User messages display the signed-in user’s name, with **You** as a fallback if the name is missing.
- Labels identify conversation participants rather than the input channel, so the user remains identified consistently whether the message came from the web app or the ESP32.
- Account role fields are not added; the label uses the existing signed-in profile name.

### Before and improvement

| Before                                                                                                                | Improved behavior                                                                                              |
| --------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------- |
| Message headers showed **ESP32 Voice** or **Web App**, which described the input source rather than who was speaking. | Assistant messages use the Kasarita logo/name, and user messages show the signed-in person’s profile name.     |
| The conversation did not consistently identify the logged-in person.                                                  | User messages are tied to the active account and fall back to **You** only when a profile name is unavailable. |

### Evidence

- [Chat.jsx](../frontend/src/pages/Chat.jsx#L59) renders account-based user labels and Kasarita assistant branding.
- [Sidebar.jsx](../frontend/src/components/Sidebar.jsx#L30) uses the same Kasarita logo treatment.
- [styles.css](../frontend/src/styles.css#L817) styles participant labels and the compact system logo.

### Verification

- Production frontend build passed after chat attribution changes.
- Source review confirms the active account name is used for user messages and channel-source labels are no longer displayed in the chat headers.

## AUDIO-NOTES-01 — ESP32 voice-note transcription and reuse

### Requirement

Allow a user to save an ESP32 voice recording as text for later reference, then use that text to create tasks or prepare a study reviewer.

### Implementation

- The user explicitly starts a saved note by saying **“Save this as a voice note”** followed by the content. Ordinary voice commands are not archived.
- Kasarita saves the recognized transcript, not the original audio recording, to the signed-in user's voice-note library.
- A small **Voice Notes** icon in the AI Companion header opens a modal listing saved transcripts, with `.txt` downloads.
- Users can ask Kasarita to extract suggested tasks, review them, and add selected tasks to the task list. They can also generate a study reviewer and download it as a text file.
- Task extraction and reviewer generation require `OPENAI_API_KEY`. Task suggestions are not added automatically.
- Supabase deployments must apply the updated `backend/supabase_schema.sql` to create the account-scoped `voice_notes` table and policy.

### Evidence

- [main.py](../backend/app/main.py#L983) recognizes the explicit ESP32 save phrase; [voice-note endpoints](../backend/app/main.py#L903) provide account-scoped note, task-suggestion, and reviewer operations.
- [save_voice_note](../backend/app/mcp.py#L373) persists transcripts, while list/read/delete operations are scoped to the account.
- [Chat.jsx](../frontend/src/pages/Chat.jsx#L151) opens [VoiceNotes.jsx](../frontend/src/pages/VoiceNotes.jsx#L23) in a modal on the AI Companion page, providing the transcript list, `.txt` downloads, task approval, and reviewer download.
- [supabase_schema.sql](../backend/supabase_schema.sql#L36) defines the voice-note table and row-level security policy.

### Verification

- Focused backend tests cover explicit saving, ordinary-command non-archiving, per-user task suggestion access, and reviewer output.
- Frontend production build passed.
- AI provider calls are mocked in tests; live provider generation has not been tested.

## PROFILE-AVATAR-01 — User profile avatar

### Requirement

Use the signed-in user’s profile icon in the AI Companion and allow the user to select a picture for their profile.

### Implementation

- The AI Companion uses a circular profile avatar beside the signed-in user’s name. It shows a person icon until a picture is selected.
- Settings allows users to add, change, or remove a profile picture. JPG, PNG, and WebP files up to 5 MB are accepted and resized before storage.
- The same profile photo is shown in Settings and the sidebar, with the existing initials/avatar fallback when no photo is set.
- The photo is saved in account-scoped app data in the current browser; it is not uploaded to the backend.

### Before and improvement

| Before                                                                                      | Improved behavior                                                                                                  |
| ------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------ |
| User messages showed only the signed-in person’s name, and the profile had no photo option. | Chat combines the signed-in name with their profile icon or selected photo.                                        |
| Profile imagery could not be customized.                                                    | Users can add, replace, and remove an image in Settings; the selected image is resized to limit local storage use. |

### Evidence

- [Chat.jsx](../frontend/src/pages/Chat.jsx#L70) shows the signed-in user’s profile icon/photo beside their name.
- [Settings.jsx](../frontend/src/pages/Settings.jsx#L47) validates and resizes image uploads; [the profile section](../frontend/src/pages/Settings.jsx#L261) offers add/change/remove controls.
- [store.jsx](../frontend/src/context/store.jsx#L255) persists the profile image with the signed-in user’s data.
- [Sidebar.jsx](../frontend/src/components/Sidebar.jsx#L81) also uses the saved profile image.

### Verification

- Production frontend build passed after profile-photo support.
- Source review confirms image type/size checks, image resizing, account-scoped storage, and the no-photo fallback.
