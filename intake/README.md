# Deadline Rescue · Assignment intake

Students can paste instructions or upload a selectable-text PDF, compare draft assignments with the source, correct them, supply effort estimates, and explicitly confirm the batch. Calendar imports populate fixed commitments for a selected 14-day window.

This package is the front door for a student's data. It turns pasted text, PDFs and `.ics` files into editable drafts, stores confirmed tasks and busy time per workspace in SQLite, and exposes both through `/api/intake`. `scheduling` reads its tasks and busy intervals (`planning_inputs`), `agent` mounts it and calls its pure functions (`extract`, `busy_intervals`), `ui/` is its client, `examples/` holds sample inputs, and `evaluation/intake/` scores the extractor.

## Where to start

Read `api.py` for the routes and storage, then `documents.py` (the extraction pipeline), which calls `when.py`, `layout.py`, `weights.py` and `suggest.py`. `assisted.py` is the optional model-backed reader.

## Files

| File | What it does |
| --- | --- |
| `__init__.py` | Package marker with a one-line description. |
| `api.py` | FastAPI app and router (prefix `/api/intake`) plus SQLite storage: `migrate`, `database`, `workspace` cookie dependency, `BodyLimitRoute`, `TaskUpdate`, `StageDraft`. Routes: `POST /parse/text`, `POST /parse/pdf`, `GET /search`, `POST /tasks/{task_id}/work`, `POST /tasks/{task_id}/finish`, `GET /workspace`, `POST /confirm`, `POST /calendar`, `PATCH /tasks/{task_id}`, `POST` and `PUT /tasks/{task_id}/stages`, `POST /tasks/clear-finished`, `DELETE /tasks/{task_id}`, `GET /documents`, `DELETE /documents/{document_id}`, `DELETE /calendars/{source}`, `DELETE /workspace`. Also serves the built UI when it exists. |
| `assisted.py` | Grounded, model-assisted extraction on the student's own key: `Reader`, `Fallback`, `Reading`, `reader_for`, `prompt`, `parse_reply`, `parse_weights`. Items the model cannot quote from the document are dropped. |
| `calendars.py` | `busy_intervals(data, start, tz_name)` expands VEVENTs (recurrence, exclusions, all-day, zones) in a 14-day window into merged half-open UTC intervals; `CalendarError`, `BusyInterval`, `expand`. |
| `documents.py` | Offline, evidence-preserving extraction: `extract(pages, source)`, `Candidate`, `effort`, `title_of`, `table_candidates`. Every draft keeps its source excerpt. |
| `kinds.py` | `suggest_kind` and `annotate_kinds` flag drafts that look like exams or quizzes (advice only). |
| `language.py` | Counts word evidence to decide if a document is Spanish: `is_spanish`, `reads_day_first`. |
| `layout.py` | Reads Markdown and delimited-table structure in pasted syllabi (`plain`, `header`, `cells`, `Table`); never decides what a deadline is. |
| `lexical.py` | Keyword retrieval over a temporary SQLite FTS5 table (`ranked_rowids`, `terms`) plus course-code helpers (`course_code`, `same_course`). Also used by `agent.memory`. |
| `library.py` | Saved document text kept in searchable chunks: `stage`, `keep`, `listing`, `remove`, `pieces`, `purge_expired`, `store_weights`. |
| `pdf.py` | `pdf_pages(data)` and `read_pdf` extract selectable text under size, page and time limits; `DocumentError`. |
| `sandbox.py` | Runs PDF and calendar parsing in a killable `forkserver` child with time and memory limits: `bounded`, `Budget`, `ParserError`. |
| `stages.py` | Prerequisite links between tasks and staged subtasks: `load_graph`, `check_graph`, `save_graph`, `chain`, `stage_positions`, `LinkError`. |
| `suggest.py` | Proposes a year for dates written without one (`suggest`, `add_suggestions`, `guess_year`). It sets `suggested_due` and never overwrites `due`. |
| `texts_errors.py` | English and Spanish text for the API's HTTP error details. |
| `texts_notes.py` | English and Spanish review notes shown beside each draft; `localize_note`. |
| `weights.py` | Reads grading weights ("Problem sets 30%") and uses them to suggest a priority: `extract_weights`, `read_weights`, `percent_for`, `Weight`. |
| `when.py` | Dates, clock times and time zones from due-date text: `deadline`, `clock`, `source_zone`, `convert`. |
| `requirements.txt` | Runtime dependencies for intake (FastAPI, uvicorn, python-multipart and the parsers). |
| `.gitattributes` | Marks `*.pdf` as binary. |
| `tests/test_api.py`, `test_intake.py`, `test_storage.py`, `test_validation.py`, `test_memory.py` | HTTP routes, confirmation, storage, migration and input validation. |
| `tests/test_extraction.py`, `test_parser_fixes.py`, `test_precision.py`, `test_real_layouts.py`, `test_course_codes.py`, `test_zones_effort.py`, `test_intake_evaluation.py` | Extraction rules, time zones and effort, real syllabus layouts, and the evaluation bundles. |
| `tests/test_assisted.py`, `test_weights.py`, `test_weights_grounded.py`, `test_weights_storage.py`, `test_kinds.py`, `test_suggest.py`, `test_stages.py`, `test_library.py`, `test_search.py` | Model-assisted reading, grading weights, kinds, year suggestions, stages, saved documents and search. |
| `tests/test_language.py`, `test_spanish_dates.py`, `test_spanish_syllabi.py`, `test_notes_spanish.py`, `test_errors_spanish.py` | Spanish detection, dates, syllabi, notes and error text. |
| `tests/test_calendars.py`, `test_pdf.py`, `test_sandbox.py` | Calendar expansion, PDF reading and the child-process limits (these keep real child processes). |
| `tests/inline_sandbox.py` | Helper that runs sandboxed parsing in-process (`use_inline_sandbox`) so API tests skip the child start-up cost. |
| `tests/legacy_plans.py` | Helper that writes rows into the legacy `intake_plans` table, which old releases wrote and plan history still reads. |

## Run locally

From the repository root, use Python 3.11+ and Node 24+ (`ui/package.json` `engines`; `ui/.nvmrc` pins it).

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install -r intake/requirements.txt
npm ci --prefix ui
npm run build --prefix ui
python -m uvicorn intake.api:app --reload
```

Open <http://127.0.0.1:8000>. The built React interface and API use the same origin. No model key is required. Set `DEADLINE_DB` to choose the SQLite path. The default is `deadline.sqlite3` in the working directory. Keep it a separate file from `DEADLINE_PLAN_DB` and `DEADLINE_AGENT_DB`: intake and scheduling each track their schema version in the file's `PRAGMA user_version`, so a shared file would make one package skip the other's migrations. Browser workspaces use an HTTP-only, `SameSite=Strict` cookie. It is re-issued on every request and expires after 180 days without a visit. For HTTPS deployment set `COOKIE_SECURE=1` and use the team's authenticated session dependency.

### Interface development

The React interface lives in [`ui/`](../ui/README.md), which covers hot reload, the page layout and its checks.

## Try the development example

1. Upload `examples/assignments.pdf`, or paste the contents of the matching text file. Choose America/New_York.
2. Compare each draft with its excerpt. Problem Set 3 is due November 29, 2026 at 5 PM. The checkpoint says “next Friday,” so supply a specific date and time. Enter each effort estimate and confirm.
3. Import `examples/classes.ics` with November 22, 2026 as the first day. Expect three 10:00–11:15 AM meetings on November 23, November 30 and December 2. November 25 is excluded.
4. Reload the page. Confirmed tasks and busy intervals persist in the same browser workspace.

## Team integration

Person 3's `agent.api:app` mounts this app through the scheduling app and resolves every owner through the shared `workspace` dependency (see the [agent handoff](../docs/agent.md)). Its tools call `intake.documents.extract(pages, source)` (the built-in reader; chat tools do not make a second model call) for evidence-linked drafts, `import_calendar` for attached calendars, and `record_work` and `confirm` when a student applies a proposal. `extract` and `busy_intervals` are pure functions that do not modify memory.

Person 2 can read `planning_inputs(owner)` with the trusted identifier supplied by the server, or use the workspace endpoint in the same browser session. `tasks[].due` and busy `start/end` are UTC ISO 8601 strings. Busy intervals are half-open. Intervals from different files can overlap. Effort is in minutes. The scheduler should filter by its own horizon and round required work up to 30-minute blocks.

| Method and path under /api/intake | Input | Result |
| --- | --- | --- |
| POST /parse/text | JSON with `text` and optional `timezone` (the workspace's IANA zone); optional BYOK headers `X-Model-Provider`, `X-Model-Name`, `X-Model-Key` | Editable candidate list; each has `reader` (`assistant` or `built-in`), its `excerpt` (the source quote) and `document` (the id of the staged document text, see `POST /confirm`). Headers `X-Intake-Reader`, `X-Intake-Model-Requests`, `X-Intake-Dropped` (ungrounded model items), `X-Intake-Dropped-Invalid`, and when relevant `X-Intake-Fallback` (why the built-in reader was used although a key was sent) and `X-Intake-Flags` (instruction-like text in the document) |
| POST /parse/pdf | Multipart `file` and optional `timezone` field; the same optional BYOK headers | Candidates with filename, page and excerpt; the same fields and headers as `/parse/text` |
| POST /confirm | JSON with timezone and reviewed tasks (a draft's optional `document` id makes its document's text saved) | `{confirmed, documents_kept, documents_skipped}`. Atomic upsert by workspace and candidate UUID. A task may carry `revision` (from `GET /workspace`); if the saved task has since changed the answer is 409 and nothing is written. Omit it for new tasks |
| GET /documents | Workspace cookie | Saved documents: `id`, `name`, `course`, `pages`, `characters` (never the text) |
| DELETE /documents/{document_id} | 64-hex document id | 204 after deleting that document's text (assignments stay); 404 if it is not saved in this workspace |
| POST /calendar | Multipart file, start (YYYY-MM-DD), timezone | `{count, source, replaced}`. Replaces the same filename's busy intervals after successful parsing; `replaced` is true when a calendar with that filename already existed |
| POST /tasks/{task_id}/work | JSON with entry_id (retry UUID) and minutes | Log partial or completed work |
| POST /tasks/clear-finished | Workspace cookie | `{removed}`: deletes finished tasks (logged minutes reach the estimate), keeping their logged minutes; unfinished tasks and assignments with an unfinished stage stay |
| POST /tasks/{task_id}/finish | JSON with optional `revision` | `{estimated_minutes, completed_minutes}`. "Done early": lowers the estimate to the minutes logged, so the task is finished. 422 with no logged work, 409 for an old `revision`; a task already finished answers unchanged |
| GET /workspace | Workspace cookie | Tasks with remaining effort (and `prerequisites`, `parent`, `stage`), busy intervals, calendar windows and plan versions |
| PATCH /tasks/{task_id} | JSON with `priority` and/or `prerequisites` (task ids; `[]` clears), optional `revision` | `{priority, prerequisites}`; 404 unknown task, 409 stale revision, 422 for a prerequisite outside the workspace or a cycle |
| POST /tasks/{task_id}/stages | JSON with `title`, `minutes`, optional local `due` and the assignment's `revision` | 201 `{id, moved_minutes, parent_minutes}`: a stage after the last one (see [staged subtasks](../docs/intake.md#staged-subtasks)) |
| PUT /tasks/{task_id}/stages | JSON with `order` (every stage id) and optional `revision` | `{order}`; 409 when the list or revision is stale |
| GET /search | q and optional course | Ranked task IDs matching title or source evidence |
| DELETE /tasks/{task_id} | Task UUID | 204 after deleting the task and any stages of it (logged minutes stay, detached, and still count against the day's limit; links re-stitch around it); 404 if it is not in this workspace |
| DELETE /calendars/{source} | Stored base filename, percent-encoded | 204 after deleting that calendar's window and busy intervals; 404 if unknown |
| DELETE /workspace | Workspace cookie | 204 after deleting every intake record for the workspace (tasks, work, busy intervals, calendars, saved and pending document text, legacy plan snapshots); the response expires the cookie so the next request starts a fresh workspace |

Served alone, `DELETE /workspace` clears intake data, which is all this server stores. In the full app (`agent.api:app`) the same path deletes agent memory (`DEADLINE_AGENT_DB`), then scheduling plan versions, approvals and study limits (`DEADLINE_PLAN_DB`), then intake records; `scheduling.api:app` alone deletes scheduling and intake data. The stores are separate files, so a store error answers 503 and keeps the cookie; intake goes last, so a retry finishes the delete. Chat-turn rate-limit timestamps (no content) are kept. In sign-in mode the owner stays the same, so deleting cannot reset that user's turn allowance; a cookie workspace gets a new owner and a fresh allowance anyway (as it does when a client drops its cookie), which `DEADLINE_AGENT_DAILY_TURNS` bounds.

Calendar imports keep replace-by-filename semantics: importing `classes.ics` twice keeps only the second import. Two different calendars that share a filename therefore overwrite each other, so the UI should warn when `replaced` is true.

### Limits

| Limit | Value | Response |
| --- | --- | --- |
| Pasted text | 80,000 characters | 422 |
| PDF upload | 5 MiB, 50 pages, 80,000 extracted characters | 413 / 422 |
| PDF content streams | 512 KiB decoded per page, 4 MiB per file | 422 (“Page N is too complex”) |
| PDF reading time | 15 s wall clock in a child process | 422 |
| Calendar upload | 1 MiB, 1,500 events | 413 / 422 |
| Calendar recurrence work | 200,000 rule periods walked from each DTSTART (or up to `COUNT`), summed over the file | 422 |
| Calendar expansion time | 10 s wall clock in a child process, counted from the child being ready (start-up has its own 30 s bound) | 422 |
| Parser child memory | 256 MiB of address space past the child's starting size, per PDF or calendar child (where the OS enforces `RLIMIT_AS`, such as Linux) | 422 |
| Parser child start | A child that the OS refuses to start (out of processes or memory) | 422, "The server is busy. Retry in a moment." |
| Calendars per workspace | 20 filenames (replacing an existing filename is always allowed) | 422 |
| Confirmed tasks per workspace | 30 | 422 |
| Declared request body | 5 MiB + 64 KiB (`Content-Length`, checked before the body is parsed) | 413 |

PDF reading and calendar expansion run in a child process (`intake/sandbox.py`, started from a `forkserver`) that is killed when its time limit is reached, because a few kilobytes of hostile input can otherwise occupy a CPU for minutes. Each child also caps how far its address space may grow past its starting size (a fork-server child re-imports the parent's `__main__`, so that size depends on the entry point), so a PDF stream that inflates to tens of megabytes fails alone instead of adding up across concurrent uploads. Request bodies are capped at `MAX_BODY_BYTES`: a larger declared `Content-Length` is refused before reading, and a chunked body is counted as it streams in and refused with 413 once it passes the cap. A production deployment should still rate-limit upload routes at the reverse proxy.

Each task has a `revision`, bumped by every write to its fields (confirm upsert, `PATCH /tasks/{id}`; logged work does not change it). Writers that show a student something to accept send the revision back so a newer edit is never overwritten (`PATCH` accepts an optional `revision` too). The SQLite schema is versioned with `PRAGMA user_version`. `intake.api.migrate` upgrades older databases in place on first use, and INSERT statements name their columns, so later migrations can add columns safely. A database written by a newer release is refused rather than downgraded.

The offline extractor recognizes common assignment headings, due cues, course codes at the start of a line and explicit English month or ISO dates with a local time. Times may follow the date (“Nov 29, 2026 at 11:59 p.m.”) or precede it (“11:59 PM on Nov 29, 2026”), and `noon` is understood. A time without AM/PM is only pre-filled when it is clearly 24-hour (13:00 or later, a leading zero such as 09:00, or any time after an ISO date). Otherwise, and for “midnight”, relative dates, missing years/times and conflicting dates, the deadline is left blank with a note to review. A deadline in a named zone (“5 PM ET”, “11 PM PST”, “(Eastern)”, “17:00 UTC”, “+05:30”) is converted to the workspace zone when the request includes `timezone`, and the note names both zones. “ET”, “Eastern” and “Eastern Time” follow daylight saving on that date; “EST” or “EDT” (likewise Central, Mountain and Pacific) only convert when they match it, because sources often write “EST” all year. Without `timezone`, for a mismatched abbreviation, or when either local time falls in a skipped or repeated daylight-saving hour, the deadline is left for review. An effort estimate with a cue (“Expect about 4 hours”, “should take 2-3 hours”, “Estimated time: 90 minutes”, “~3 hrs”) pre-fills `minutes`; a range uses its upper bound, and conflicting, zero or over-two-week estimates are left blank. Durations without a cue, such as “within 48 hours” or “30 minutes before your section”, are ignored. A date-only deadline is rejected at confirmation (422) instead of becoming midnight. Scans need pasted text. Complex layouts can require manual corrections. Raw uploads and calendar descriptions are discarded. The saved source excerpt remains visible to the student.

Calendar support includes weekly/daily recurrence, exclusions, exceptions, all-day events, floating times in the chosen zone, and time-zone-aware events. Transparent/canceled events do not block time. Subdaily recurrence rules are rejected. Reimport the calendar when the planning window moves.

## Run regression tests

```sh
python -m pip install -r requirements-dev.txt
python -m pytest --cov          # or: python -m unittest discover -v -s intake/tests
npm test --prefix ui     # interface tests: API client, helpers and React components (Vitest + Testing Library)
```

These development tests cover source evidence, both upload formats, multi-page page attribution, clock and time-zone ambiguity, atomic confirmation, repeat submissions, deletion and browser-workspace isolation, cookie attributes, calendar reimport and limits, recurrence exclusions and overrides, transparency, daylight-saving transitions, extreme UTC offsets, schema migration and the hostile-input time limits. See the [extraction evaluation](../evaluation/intake/README.md) (24 development/held-out bundles plus a 10-bundle stress split) and [memory design, history integration and upload transcript](../docs/intake.md).
