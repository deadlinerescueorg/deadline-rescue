# scheduling/

Deterministic planning for Deadline Rescue. This package turns confirmed intake data (tasks, busy time, logged work) into study sessions with an OR-Tools CP-SAT solver, checks every plan with an independent validator, stores versioned drafts and explicit approvals, and writes the plain-language text a student reads. `intake_adapter.py` reads the workspace saved by `intake/` and builds a `ScheduleRequest`; `api.py` also registers two `/api/intake` hooks that run when intake confirms a workspace or finishes a task. The `agent/` package does not plan on its own: it calls these functions (explanations, what-if, pace, rest changes) so the chat agent and the UI give the same answers.

| File | What it does |
| --- | --- |
| `__init__.py` | One-line package docstring. |
| `api.py` | FastAPI router (`/api/scheduling`) for drafts, approval, export, feed, constraints, reminders, language, pace and recap. Key types: `PreviewRequest`, `SchedulePreview`, `Draft`, `PlanningContext`; helpers `draft_schedule`, `draft_replan`, `triage_result`. Routes: `POST /preview`, `POST /versions/{version_id}/replan`, `GET`/`PUT /pins`, `POST /versions/{version_id}/move`, `POST /versions/{version_id}/slot-options`, `POST /what-if`, `POST /what-if/apply-limits`, `POST /versions/{version_id}/preview-link`, `POST /versions/{version_id}/apply-link`, `POST /versions/{version_id}/approve`, `POST /versions/{version_id}/checkins`, `GET /versions/latest-approved`, `GET /versions/{version_id}/calendar.ics`, `GET`/`POST`/`DELETE /feed`, `GET`/`HEAD /feed/{token}.ics`, `GET`/`PUT /constraints`, `PUT /constraints/rest`, `GET`/`PUT /reminders`, `GET`/`PUT /language`, `GET /pace`, `POST /pace/apply`, `GET /recap`. A second router, `intake_hooks` (`/api/intake`), adds `POST /confirm` and `POST /tasks/{task_id}/finish`. |
| `models.py` | Scheduling inputs and sessions, independent of storage and OR-Tools: `ScheduleRequest`, `Task`, `Session`, `TimeInterval`, `BusyInterval`, `LoggedWork`, `RestRules`, `MealWindow`, plus enums `Importance`, `TaskKind`, `RestRule`. |
| `solver.py` | Builds and solves the CP-SAT model of one Boolean per task and free 30-minute block. Entry point `solve_schedule`; returns `SolveResult` with a `SolveStatus`. Internals include `_Search`, `_Objective`, `_Encoding`. |
| `validation.py` | Checks a candidate plan without using the solver. `validate_schedule` returns `Violation`s (`ViolationCode`); `task_shortfalls`, `head_start_progress`, `weighted_shortfall` support partial (triage) plans. |
| `replan.py` | Replans remaining work while keeping recorded completed sessions. `replan_schedule` returns a `ReplanResult`; `plan_changes` builds a `PlanDiff` of `MovedSession`s. |
| `slot_options.py` | Validated alternatives for moving one session or recovering missed work. `slot_options` returns `SlotOption`s; `Relocation` and `RelocationSearch` describe a move. |
| `spacing.py` | Spaced review for exams and quizzes. `plan_spacing` and `exam_spacing` choose review days; types `DayRule`, `SpacingPlan`, `ExamSpacing`. |
| `constraints.py` | Student-declared hard limits (daily cap, allowed hours, blocked time, rest). Models `StudentConstraints`, `BlockedTime`, `MealTime`, `RestSettings`; `apply_constraints` applies them to a request. |
| `intake_adapter.py` | Converts confirmed intake workspace data into scheduling inputs. `request_from_intake` returns an `IntakeScheduleRequest`; `logged_by_day` and `linked_tasks` are helpers. |
| `plan_store.py` | Persists versioned drafts, approvals, pins, constraints, reminders and check-ins. Class `PlanStore`, with `PaceTask` and errors `StaleConstraintsError`, `StalePinsError`, `StaleReminderError`, `UnreadableVersionError`. |
| `checkins.py` | Session check-ins. `session_blocks` merges back-to-back blocks, `session_id_for` gives a stable id, `split_by_local_day` splits by day; `CheckIn` record. |
| `explain.py` | Deterministic explanations of solver outcomes and replan changes: `explain_infeasible`, `explain_triage`, `explain_head_starts`, `explain_spacing`, `explain_rest`, `explain_moves`, `explain_changes`, `explain_order`, `explain_waiting`, `capacity_shortfalls`. |
| `whatif.py` | Pure plain-language summary for the what-if preview: `what_if_summary`, `WhatIfFacts`, `change_clauses`, `shortfall_clause`, `what_if_status`. |
| `pace.py` | Learns actual versus estimated pace with a damped average. `estimate_pace` returns `Pace` from `PaceSample`s; `ratio_for`, `scaled_total`. |
| `pace_report.py` | Builds and applies the pace report: `build_report`, `apply_suggestions`, `pace_tasks`; types `PaceReport`, `Suggestion`. |
| `recap.py` | Read-only weekly recap. `build_recap` gathers facts, `compute_week` does the arithmetic; helpers `monday_of`, `week_bounds`, `longest_run`, `compare`. |
| `recap_copy.py` | Warm, non-shaming recap wording: `compose`, `slipped_note`, `plural`, `duration`; `WeekStats`, `RecapText`. |
| `reminders.py` | Calendar-reminder preference; `check_reminder_minutes` validates it. |
| `export.py` | iCalendar output for an approved version: `export_plan_ics`, `export_feed_ics`, `StoredPlanVersion`. |
| `feed.py` | Secret calendar-feed support: tokens (`new_token`, `hash_token`, `is_well_formed`), rate limiting (`SlidingWindow`, `KeyedWindows`, `FeedRateLimiter`) and log redaction (`redact_feed_tokens`, `RedactFeedTokens`, `install_log_redaction`). |
| `language.py` | Request language (`X-Chat-Language`, then `Accept-Language`): `request_language`, `header_language`, `explicit_language`, `LocalizedHTTPException`, `install_localized_errors`. |
| `catalog.py` | `Catalog`, the English/Spanish template catalog, split out to avoid an import cycle with `language.py`. |
| `wording.py` | Bilingual date, time and list helpers (`short_date`, `day_label`, `clock`, `join_and`, `join_es`). |
| `texts_calendar.py`, `texts_errors.py`, `texts_explain.py`, `texts_pace.py`, `texts_recap.py`, `texts_whatif.py` | English and Spanish templates for the `.ics` text, API errors and notices, plan explanations, pace report, recap and what-if summary. |
| `texts_validation.py` | Spanish rewrites of common Pydantic 422 problems; `localize_problem`. |
| `requirements.txt` | Pins `icalendar`, `ortools` and `pydantic`. |
| `tests/` (solver and validation) | `test_solver*.py`, `test_schedule_validation.py`, `test_contiguity.py`, `test_prerequisites.py`, `test_staged_tasks.py`, `test_exam_spacing.py`, `test_head_start*.py`, `test_triage*.py`, `test_rest*.py`, `test_constraints.py`, `test_availability.py`, `test_replan.py`. |
| `tests/` (evaluation) | `test_evaluation*.py`: scored plan-quality cases (oracle, repair, exam, rest, staged, triage, head start, token budget). |
| `tests/` (API and storage) | `test_preview_api.py`, `test_plan_quality_api.py`, `test_what_if_api.py`, `test_plan_store.py`, `test_intake_adapter.py`, `test_checkins.py`, `test_export.py`, `test_calendar_feed.py`. |
| `tests/` (text and language) | `test_explain*.py`, `test_what_if_copy.py`, `test_pace*.py`, `test_recap*.py`, `test_language*.py`, `test_validation_language.py`. |

## Where to start

Read `models.py` for the data shapes, then `solver.py` (`solve_schedule`) and `validation.py`. To follow a request, start at `POST /preview` in `api.py` and trace `draft_schedule` into `intake_adapter.request_from_intake`.
