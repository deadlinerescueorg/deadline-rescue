# ui/src

The React front end of Deadline Rescue, built with Vite (entry: `main.jsx`). `App.jsx` is the single page: a one-sentence summary of where the student stands, intake (add work, review details), the saved assignments, the week calendar and plan actions, and a settings drawer. Components talk to the server through `api.js` and the `/api/...` paths declared next to them. Plain `.js` modules hold the pure logic (time maths, plan merging, storage keys) so it can be tested without React. All user-facing text lives in [`i18n/`](./i18n/README.md). Tests sit next to their subject; `*.es.test.*` files re-run the same checks in Spanish.

## Shell and entry

| File                              | What it does                                                                                                                                                        |
| --------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `main.jsx`                        | Mounts the app into `#root`, loads fonts and `style.css`, registers the service worker.                                                                             |
| `App.jsx`                         | The page: state, intake flow, plan and settings wiring. Tests: `App.test.jsx`, `App.flows.test.jsx`, `App.stages.test.jsx`, `App.es.test.jsx`, `shell.es.test.jsx`. |
| `ErrorBoundary.jsx`               | Keeps one crashing panel from blanking the page. `ErrorBoundary.test.jsx`.                                                                                          |
| `SectionStatus.jsx`               | Status line and failure alert shown beside the control that caused it.                                                                                              |
| `SettingsDrawer.jsx`              | Modal drawer sliding in from the right that holds the settings panels. `SettingsDrawer.test.jsx`.                                                                   |
| `Hero.jsx`, `summary.js`          | The top headline and next step (`Hero` picks the state; `summary()` holds the copy). `Hero.test.jsx`, `summary.test.js`, `summary.es.test.js`.                      |
| `HeroVisual.jsx`, `heroVisual.js` | Small animated week picture in the hero (`paintWeek`, `studyWeek`). `heroVisual.test.js`.                                                                           |
| `style.css`                       | Design tokens and global page styles, light/dark and palettes.                                                                                                      |

## Intake: add and review work

| File                          | What it does                                                                                                                                                                         |
| ----------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `AddAssignments.jsx`          | Paste instructions or drop a syllabus PDF to extract assignments.                                                                                                                    |
| `DropZone.jsx`                | File picker styled as a drop area.                                                                                                                                                   |
| `ReviewDrafts.jsx`            | "Check details": edit, discard or add found assignments, then save. `ReviewDrafts.test.jsx`, `ReviewDrafts.es.test.jsx`.                                                             |
| `drafts.js`                   | Pure helpers for the review list: `draftKey`, `mergeDrafts`, `mergeSummary`, 30-item cap. `drafts.test.js`, `drafts.es.test.js`.                                                     |
| `persist.js`                  | Keeps the review list in localStorage across reloads (`loadReview`, `saveReview`). `persist.test.js`.                                                                                |
| `Checklist.jsx`               | Saved assignments as progress bars, with idempotent "Log time". `Checklist.es.test.jsx`.                                                                                             |
| `intake.es.test.jsx`          | Spanish tests across the intake forms.                                                                                                                                               |
| `CalendarImport.jsx`          | Upload an `.ics` file so plans avoid busy times.                                                                                                                                     |
| `BusyTimes.jsx`               | Imported calendars grouped by source, with per-source removal.                                                                                                                       |
| `PlanningWindow.jsx`          | Time zone and first day of the 14-day planning window. `PlanningWindow.test.jsx`.                                                                                                    |
| `StudyLimits.jsx`             | Daily maximum and blocked times (`/api/scheduling/constraints`).                                                                                                                     |
| `RestSettings.jsx`, `rest.js` | Days off, meals and no-study hours (`/api/scheduling/constraints/rest`); `rest.js` holds the API shape, form state and summary. `RestSettings.test.jsx`, `RestSettings.es.test.jsx`. |

## Calendar and plan

| File                                                            | What it does                                                                                                                |
| --------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------- |
| `ScheduleDraft.jsx`                                             | Make, replan, approve and export schedule versions; shows what moved or why work cannot fit. `ScheduleDraft.es.test.jsx`.   |
| `WeeklySchedule.jsx`, `WeeklySchedule.css`                      | Week calendar: time grid on wide screens, day agenda on phones. `WeeklySchedule.test.jsx`, `WeeklySchedule.es.test.jsx`.    |
| `DeadlineMap.jsx`, `DeadlineMap.css`                            | Links assignment steps and study days to the schedule and its slot options.                                                 |
| `plan.js`                                                       | Pure helpers: titles, durations, `mergeSessions`, colours, local-day grouping. `plan.test.js`, `plan.es.test.js`.           |
| `time.js`                                                       | Time zone, date and id helpers shared by planning screens (`WINDOW_DAYS`, `zonedToIso`). `time.test.js`, `time.es.test.js`. |
| `InfeasibleHelp.jsx`                                            | One-click ways to make an over-full plan fit. `InfeasibleHelp.es.test.jsx`.                                                 |
| `WhatIfPreview.jsx`                                             | Preview a change before saving (`POST /api/scheduling/what-if`). `WhatIfPreview.test.jsx`, `WhatIfPreview.es.test.jsx`.     |
| `LiveWhatIf.jsx`                                                | Try a limit or evening off with the real planner, then save explicitly. `LiveWhatIf.test.jsx`.                              |
| `PlanComparison.jsx`, `PlanComparison.css`, `planComparison.js` | Before/after view of a replan; `comparePlans` and `mergeMoves` do the diff.                                                 |
| `MoveSessionDialog.jsx`                                         | Preview and confirm moving a session (drag or time picker).                                                                 |
| `PlanPins.jsx`, `planPins.js`                                   | Pinned blocks and the controls for them (`/api/scheduling/pins`, `overlapsPin`, `pinReasons`).                              |
| `StepLinkPreview.jsx`                                           | Preview an added prerequisite step with the same planner.                                                                   |
| `WeekPlayhead.jsx`                                              | Projects remaining effort for the week from future work.                                                                    |
| `PaceSuggestions.jsx`                                           | Optional new estimates learned from finished work; accept one at a time. `PaceSuggestions.test.jsx`.                        |
| `WeeklyRecap.jsx`                                               | Gentle look back at the week. `WeeklyRecap.test.jsx`.                                                                       |
| `useMediaQuery.js`                                              | Tracks a CSS media query (agenda and tabs on phones).                                                                       |
| `useNow.js`                                                     | Current time as state, refreshed each minute.                                                                               |

## Focus and check-ins

| File                | What it does                                                                                                  |
| ------------------- | ------------------------------------------------------------------------------------------------------------- |
| `TodaySessions.jsx` | Today's remaining sessions with "Start session" (opens 15 minutes early).                                     |
| `FocusSession.jsx`  | Full-screen focus view with timer, pause and "I'm done". `FocusSession.test.jsx`, `FocusSession.es.test.jsx`. |
| `focusTimer.js`     | Pure timer maths and its localStorage slot (`startedAt`, `pauses`, `finishedAt`). `focusTimer.test.js`.       |
| `useFocusTimer.js`  | React hook over the stored timer, syncs tabs, optional chime.                                                 |
| `CheckIns.jsx`      | One tap per finished session: Done, Partly or Missed. `CheckIns.test.jsx`.                                    |

## Assistant

| File                                  | What it does                                                                                                                                              |
| ------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `AgentChat.jsx`                       | Planning assistant chat: plans, questions, blockers, answers, proposals, action log (`/api/agent`). `AgentChat.test.jsx`, `AgentChat.es.test.jsx`.        |
| `MessageBody.jsx`                     | Renders replies as safe Markdown (no raw HTML or images).                                                                                                 |
| `Citations.jsx`, `citations.js`       | Quoted sources under answers; `citationList` drops malformed entries.                                                                                     |
| `chatLog.js`                          | `groupActions` collapses repeated log entries.                                                                                                            |
| `ExtensionEmail.jsx`, `emailDraft.js` | Dialog for drafting an extension email; shared constants and text helpers. `ExtensionEmail.test.jsx`, `ExtensionEmail.es.test.jsx`, `emailDraft.test.js`. |
| `AssistantSettings.jsx`               | Settings for the student's own model key. `AssistantSettings.test.jsx`.                                                                                   |
| `modelKey.js`                         | Stores `{provider, model, key}` in the browser only. `modelKey.test.js`, `modelKey.es.test.js`.                                                           |
| `SavedDocuments.jsx`                  | Lists and deletes documents the assistant can quote. `SavedDocuments.test.jsx`.                                                                           |
| `DeleteAllData.jsx`                   | "Your data": delete everything stored for this workspace, with an inline confirm dialog.                                                                  |

## Settings

| File                                            | What it does                                                                                                     |
| ----------------------------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| `AppearanceSettings.jsx`, `theme.js`            | Light/dark mode and palette; `theme.js` stores and applies them. `AppearanceSettings.test.jsx`, `theme.test.js`. |
| `LanguageSettings.jsx`                          | English, Espanol or match browser. `LanguageSettings.test.jsx`.                                                  |
| `CalendarFeed.jsx`, `calendarFeed.js`           | Subscribe to approved plans from a calendar app; path and `webcal://` helper. `CalendarFeed.test.jsx`.           |
| `CalendarReminders.jsx`, `calendarReminders.js` | Reminder lead time (Off, 5, 10, 15, 30 minutes). `CalendarReminders.test.jsx`.                                   |

## Offline and PWA

| File                                | What it does                                                                                                                |
| ----------------------------------- | --------------------------------------------------------------------------------------------------------------------------- |
| `offline.js`, `offline.css`         | Tiny store for offline state and the banner/hint styles. `offline.test.js`, `offline.es.test.jsx`, `offlinePolicy.test.js`. |
| `OfflineBanner.jsx`                 | Banner when the plan shown is the saved copy. `OfflineBanner.test.jsx`.                                                     |
| `InstallHint.jsx`, `installHint.js` | One-time "Add to home screen" hint and its logic. `installHint.test.js`.                                                    |
| `serviceWorker.js`                  | Registers the worker in production and sends it the workspace scope. `serviceWorker.test.js`, `serviceWorkerPurge.test.js`. |

## Shared services

| File     | What it does                                                                                                   |
| -------- | -------------------------------------------------------------------------------------------------------------- |
| `api.js` | Thin client for the workspace APIs (`BASE`, `CSRF_HEADERS`, `LANGUAGE_HEADER`, `modelHeaders`). `api.test.js`. |
| `i18n/`  | Translations and formatting; see [i18n/README.md](./i18n/README.md).                                           |

## Generic tests

| File                     | What it covers                          |
| ------------------------ | --------------------------------------- |
| `manifest.test.js`       | The web app manifest.                   |
| `themeContrast.test.js`  | Colour contrast of themes and palettes. |
| `serviceWorker*.test.js` | Worker registration and cache purge.    |
| `*.es.test.*`            | Spanish variants of the English tests.  |
