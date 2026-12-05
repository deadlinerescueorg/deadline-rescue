# Deadline Rescue: design document

COMS 4995-15, Introduction to Designing LLM Agents. Final project design
document (the week-4 deliverable in the [proposal](proposal.md)).

This document describes the whole system. Each component's handoff has the
full detail, including API contracts, walkthroughs and per-module tests:

- [Appendix A: intake and memory](intake.md) (Person 1, Trisha Raji Srikanth), with the
  [intake README](../intake/README.md) and the
  [79-bundle evaluation](../evaluation/intake/README.md)
- [Appendix B: scheduling, replanning and export](scheduling.md) (Person 2, Yicheng Liu)
- [Appendix C: chat agent, tools, guardrails and identity](agent.md) (Person 3, Kaitlyn Bassford)

When this document and an appendix disagree, the code and the appendix are
authoritative. This summary was checked against `main` at commit `232645f`
(2026-12-01).

## 1. Problem and purpose

Students who fall behind in several courses have to reconcile unfinished work,
fixed commitments and competing deadlines. A static calendar cannot decide how
to redistribute remaining work when an assignment takes longer than expected
or an evening disappears. Deadline Rescue keeps a feasible study plan and
revises it through conversation as circumstances change.

The design separates judgment from correctness:

- An LLM interprets plain-language updates ("I lost Thursday evening", "I
  finished an hour of the lab") and decides which tool to call.
- Deterministic code parses documents, solves the schedule, independently
  validates every plan, and enforces approval before anything is exported.

## 2. Users and scope

The users are university students managing up to five courses. The scope
follows the proposal (section 1):

| In scope | Limit in the implementation |
| --- | --- |
| Confirmed tasks per workspace | At most 30 unfinished assignments that are not yet due (`intake.api.MAX_TASKS`); finished and past-due ones do not count, and 300 in all (`MAX_STORED_TASKS`) |
| Planning horizon | 14 local calendar days from a chosen start date, in an IANA time zone |
| Block size | 30-minute study blocks; estimates round up to whole blocks |
| Inputs | Selectable-text PDFs (5 MiB, 50 pages), pasted instructions, `.ics` calendars (1 MiB) |
| Student-supplied data | Effort estimates, deadline corrections and explicit confirmation of every task |
| Agent actions | Plan, record progress (via proposals), explain changes, offer export of an approved plan |

Out of scope, as proposed: scanned documents, live LMS integrations and
automatic submission. Tasks due before the planning window are reported as
`excluded_task_ids`; tasks due after it get a fair-share head start (see
[scheduling](scheduling.md)).

## 3. Architecture

`agent.api:app` is the deployable application. It adds the agent routes and
mounts `scheduling.api:app`, which in turn mounts `intake.api:app` and the built
React UI. All three resolve the workspace owner through the same
`intake.api.workspace` dependency, so chat, intake, approval, replanning and
export always act on one workspace.

```mermaid
flowchart LR
    subgraph Client["Browser (untrusted client)"]
        UI["React UI<br/>summary, review, week grid,<br/>assignments, chat, settings"]
    end

    Proxy["Optional authenticating<br/>reverse proxy<br/>(DEADLINE_IDENTITY_HEADER)"]

    subgraph Server["Python server: uvicorn agent.api:app"]
        Agent["agent.api:app<br/>/api/agent/*<br/>turn loop, tools, proposals"]
        Sched["scheduling.api:app<br/>/api/scheduling/*<br/>CP-SAT solver, validator, export"]
        Intake["intake.api:app<br/>/api/intake/*<br/>parsers, confirmation, search"]
        Static["Built UI<br/>(ui/dist)"]
        Identity["agent.identity<br/>owner = cookie or<br/>HMAC(secret, identity)"]
        Agent -- mounts --> Sched
        Sched -- mounts --> Intake
        Intake -- serves --> Static
        Identity -. overrides workspace dependency .-> Agent
        Identity -.-> Sched
        Identity -.-> Intake
    end

    subgraph Stores["SQLite stores (one file each)"]
        DB1[("DEADLINE_DB<br/>deadline.sqlite3<br/>tasks, busy time,<br/>work log")]
        DB2[("DEADLINE_PLAN_DB<br/>deadline-plans.sqlite3<br/>plan versions, approvals,<br/>constraints")]
        DB3[("DEADLINE_AGENT_DB<br/>deadline-agent.sqlite3<br/>chat, actions, decisions,<br/>proposals")]
    end

    LLM["OpenRouter or Gemini<br/>tool-calling model<br/>(untrusted output)"]
    Docs["Course PDFs, pasted text, .ics<br/>(untrusted data)"]

    UI -- HTTPS --> Proxy --> Agent
    UI -. "direct, cookie workspace" .-> Agent
    Docs --> UI
    Intake --- DB1
    Sched --- DB2
    Agent --- DB3
    Agent -- "chat completions,<br/>student's own key" --> LLM
```

### Trust boundaries

| Boundary | What crosses it | How it is constrained |
| --- | --- | --- |
| Documents into the app | PDF text, pasted text, calendar events, file names | Size, page and event limits. Parsed into candidates that the student must review and confirm. The extracted text of a PDF or paste is held as a pending document, kept (searchable, listed, deletable) only once the student confirms assignments from it, with per-document, per-workspace count and size caps and content-hash dedupe; unconfirmed text expires after 24 hours. Text the student pastes into chat is their own message and reaches the model as the user turn; if a multi-line message contains instruction-like phrases, a `guardrail` action is logged on arrival and the model is told to treat the pasted part as data. Text derived from documents and saved records (parsed candidates, excerpts, calendar names, task titles) reaches the model only JSON-encoded inside an escaped `<untrusted_data>` envelope, and instruction-like phrases are logged as `guardrail` actions. |
| Document to the student's model (optional) | Pasted or PDF text, when the student saved a key | Only on `/parse/text` and `/parse/pdf` with the BYOK headers. The document is fenced as untrusted data, the model gets no tools, and its JSON items must quote the document verbatim; dates come from the built-in parser. Output becomes only drafts the student confirms. See [Grounded extraction](#grounded-extraction-threat-model). |
| Model into the app | Tool calls and reply text | Tool arguments are validated by pydantic models with `extra="forbid"`. The owner, clock and planning window come from the server. There is no approve tool, export only links to an existing current approval, and writes to confirmed records become proposals. |
| Student clicks | Confirm, Apply, Approve plan, Download | Only these HTTP routes change confirmed records or approvals. Apply re-validates the proposal and goes through intake's and scheduling's own checks. |
| Identity proxy | The authenticated user header | Optional. The proxy must strip client copies of the header and be the only route to the app. A missing secret answers 503; missing, duplicated or oversized identities answer 401. The raw identity is never stored. See [Appendix C](agent.md#identity-and-workspaces). |
| Calendar apps and the open internet | One public read route, `GET /api/scheduling/feed/<token>.ics` | A bearer token in the URL is the only credential. Only a hash is stored; unknown tokens are a uniform 404; reads are rate limited; the body is the latest approved plan and nothing else. See [Calendar feed threat model](#calendar-feed-threat-model). |
| Workspaces | Rows in all three stores | Every query is keyed by the server-derived owner. The adversarial evaluation checks that another workspace's records cannot be read, changed or disclosed. |

## 4. Agent decision flow

One chat turn retrieves memory, lets the model call tools, and ends in exactly
one of four outcomes: `plan`, `clarification`, `blocker` or `answer`. Changes
to confirmed records are proposals that wait for the student.

```mermaid
sequenceDiagram
    autonumber
    actor S as Student
    participant UI as React UI
    participant A as agent.api (turn loop)
    participant M as Agent memory (SQLite)
    participant L as OpenRouter model
    participant T as Tools (intake + scheduling)
    participant P as Plan store (SQLite)

    S->>UI: "I lost this morning to an appointment"
    UI->>A: POST /api/agent/chat (message, window, optional file)
    A->>M: retrieve snapshot, FTS-matched decisions, recent chat
    loop at most 8 model steps, 90 s budget
        A->>L: system prompt + fenced memory + tools
        L-->>A: tool call (JSON arguments)
        A->>T: validated call (owner from server)
        T-->>A: result, fenced as data
    end
    A->>M: store proposal (pending), action log, decision
    A-->>UI: outcome + reply + proposal
    S->>UI: Apply
    UI->>A: POST /api/agent/proposals/{id}/apply
    A->>T: intake/scheduling write (re-validated)
    A->>T: replan from latest version (CP-SAT + validator)
    T->>P: save new draft version
    A-->>UI: moved sessions + deterministic explanation
    S->>UI: Approve this plan
    UI->>P: POST /api/scheduling/versions/{id}/approve
    S->>UI: Download calendar
    UI->>P: GET /api/scheduling/versions/{id}/calendar.ics
    P-->>UI: calendar (only if approved, latest, inputs unchanged, valid)
```

Retry and failure policy (detail in [Appendix C](agent.md#decision-flow)):

- A failing tool is reported to the model. Its third failure in one turn ends
  the turn with a blocker naming the tool (`tool:<name>`).
- Model failures (HTTP 429/5xx, malformed or empty replies) are retried at
  most twice and timeouts once, and no retry starts with less than one
  per-call timeout (30 s) of the turn budget left. Rejected requests stop
  immediately. The attempts of one call are one action-log entry, and the
  model's ID appears only in the server log.
- A solver timeout is never `infeasible`. If the solver already holds a
  complete plan that passes validation, that plan is returned as `feasible`;
  otherwise the result is `unresolved`. Infeasibility is only claimed when
  CP-SAT proves it, and the explanation cites the first deadline whose required
  work exceeds the free time before it. After an infeasible result the student
  (or the assistant, with `generate_triage_plan`) can ask for the best plan
  anyway: a draft labelled `triage` that plans the most important work first,
  obeys every hard rule and names each assignment it cuts short or skips.
- A blocker never approves or replaces a plan, so the last valid approved plan
  is preserved.

### Model configuration

The agent talks to any tool-capable model through an OpenAI-compatible
chat-completions endpoint at temperature 0 (`agent/llm.py`). The app is
bring-your-own-key: each student picks `openrouter` or `gemini` (Google AI
Studio) and supplies their own key and model in Settings, so the server holds
no model key (see the threat model below). `DEADLINE_AGENT_PROVIDER` and the key
variables only configure the offline evaluation scripts. Endpoints, key variables and defaults live in one allowlist in
`agent/providers.py`, shared with the scheduling baseline; no URL is taken from
the environment or from input, which closes off server-side request forgery.
The proposal asked for a free-model configuration. The team chose, on
OpenRouter:

| Role | `DEADLINE_AGENT_MODEL` |
| --- | --- |
| Primary | `nvidia/nemotron-3-ultra-550b-a55b:free` |
| Fallback | `google/gemma-4-31b-it:free` |

The [2026-12-01 smoke check](../evaluation/smoke/README.md) confirmed that the
primary model works with this app. It shows that the configuration works; it
is not an evaluation (see section 8).
OpenRouter's `:free` models have per-minute and daily request limits, so long
evaluation runs can hit `model:rate_limited` blockers.

**Gemini.** The default model is `gemini-3-flash-preview`. Gemini 3
tool calls carry an opaque `extra_content.google.thought_signature` that must
come back unchanged on the assistant message in later steps, or Google returns
HTTP 400. The client keeps it on each tool call and the loop echoes it for the
rest of the turn; it is never shown to the student or stored. Data note: on
Google's unpaid tier, prompts and responses may be used to improve Google's
products and read by human reviewers, so do not send sensitive or personal data
through a free key. See [the agent guide](agent.md#using-gemini).

### BYOK threat model

**Asset.** A student's Gemini or OpenRouter key, which spends their quota or credit.

**Trust boundaries.** Browser to app server, and app server to the provider. The key crosses both, once per request, in the `X-Model-Key` header and then in `Authorization: Bearer`.

**Where the key can appear.** In browser storage (`sessionStorage`, or `localStorage` if the student opts in), in request headers, and in server memory for the duration of one request. It cannot appear in a URL, query string, request body, database row, action log, chat history, access log (which records paths only), response, error detail or traceback.

**Controls.**

- Provider allowlist with fixed endpoints in `agent/providers.py`; no URL comes from the client, so the key cannot be sent to an attacker's host (SSRF guard).
- The `X-Requested-With` CSRF header on chat and key-test requests, so another site cannot make a student's browser spend their key.
- Headers read by hand so no 422 body echoes them; model and key shape validation; a model name that looks like or contains the key is refused.
- Fixed error strings raised `from None`, and `[redacted]` for any reply text or tool-call argument that repeats the key.
- Per-workspace limits on chat turns and on key tests (5 a minute, 30 a day), a server-wide cap on key tests (30 a minute, 1,000 a day) so the server cannot be used as a stolen-key checker, plus the optional server-wide daily chat cap. A missing key is a 400 with no upstream call.
- Storage choice: `sessionStorage` by default so the key dies with the tab; the "Remember on this device" opt-in moves it to `localStorage`, and Forget removes every copy.

**Residual risks.**

- The key transits server memory on every request. A malicious or compromised operator could capture it, so students must trust the deployment, as with any BYOK web app.
- A reverse proxy in front must not log request headers.
- Script running on the page origin can read browser storage. React escapes model text and the UI has no `dangerouslySetInnerHTML`, and remember is off by default, but an XSS bug would expose the key. Do not use "Remember" on a shared computer.
- On Google's unpaid tier, prompts may be used to improve its products.
- A student's own key quota is theirs to manage.

### Grounded extraction threat model

When the parse request carries a usable BYOK key, `intake/assisted.py` asks the student's model to list deadlines (rationale and rules in [Appendix A](intake.md#grounded-model-assisted-reading-optional)).

**Assets.** The integrity of drafts (a wrong deadline that the student confirms produces a wrong plan), the student's key, and the workspace's confirmed records.

**Threats and controls.**

- *Fabrication.* A model can invent an assignment or a date. Every item must quote one page of the document (`source_quote`, after Unicode, dash, quote and whitespace normalization) and its `due_text` must lie inside the quote on whole tokens; others are dropped and counted. The deadline is computed by the built-in date parser from the document's own text at `due_text`, plus an AM/PM marker or time zone that follows it, so a date that is not written in the document cannot reach a draft, leaving out a zone cannot make a deadline local, and a missing year, AM/PM or unambiguous order leaves the draft blank for review. In a table row (read from the document's own line), the time can only come from the same work's own "due" cell. Estimates must lie after the item's quote and before the next item's quote or the next due cue or date. Titles are the model's wording: one that is not part of its quote carries a note asking the student to check it.
- *Prompt injection in the document.* The document is JSON-encoded in the escaped `<untrusted_data>` envelope, the system prompt says to extract only and ignore instructions, and the model has no tools. Even a fully obedient model can only return items: the parse routes write nothing, and drafts are saved only when the student confirms them. A document can still make the model extract an injected but quoted line (for example a fake "assignment"); it is shown as a draft with its quote and the guardrail flag note, like any other draft the student checks.
- *Resource abuse.* Items, quote and due-phrase lengths are capped; one request per parse with a 150-second deadline (`DEADLINE_EXTRACT_TIMEOUT`), a 16,384-token output cap and, on OpenRouter, a 4,096-token reasoning budget.
- *Anonymous spending.* The parse routes resolve the workspace like every other route, so in sign-in mode a request without a valid identity is refused (401, or 503 when misconfigured) before any model call. Another site cannot make a student's browser spend the key: it lives in browser storage and travels only in custom `X-Model-*` headers, which a cross-site request can carry only after a CORS preflight this app never grants.
- *Key exposure.* Same controls as chat (above): the headers are parsed by `agent/byok.py`, unusable settings fall back without any request or echo, reply text that repeats the key is redacted, and no log line, response, header or database row contains it. The parse routes never use the server's environment keys.
- *Availability.* Any failure (timeout, 429, 5xx, refused key, non-JSON reply, or a reply whose every item is dropped) falls back to the rule-based reader, and the student is told in one sentence.

**Residual risks.** The document text is sent to the student's chosen provider. Titles and course names are the model's wording and can differ from the document (they are shown beside the verbatim quote). A real quote can be attached to the wrong work, which the student must catch in review.

### Calendar feed threat model

**Asset.** The titles and times of a student's approved study sessions ("Chem lab report", "Tuesday 7 pm"). They say which courses the student takes and when they are free.

**Trust boundary.** The feed is the one route that answers without a cookie or sign-in, because calendar apps cannot send either. Whoever holds the URL is, for that route, the student.

**Who might attack it.** Someone who guesses or enumerates URLs; someone who learns a URL (shared screen, chat, browser history, a log, a calendar app's sharing); someone who steals a database or backup; someone who floods the route; a hostile web page.

**Controls.**

- *Guessing.* 256-bit tokens from `secrets.token_urlsafe`, so enumeration is infeasible. Unknown, malformed and revoked tokens return the same plain 404, so the response does not reveal whether a token ever existed; lookup is by SHA-256 digest through an index, so timing carries nothing about the token's characters, and the digest match is confirmed with `hmac.compare_digest`. A global budget for unknown tokens bounds guessing, and valid fetches do not draw on it.
- *Database theft.* Only the SHA-256 of a token is stored. A fast unsalted hash is adequate because the input is 256 random bits, not a password; stolen hashes cannot be reversed into URLs.
- *Leakage by exposure.* The page warns that anyone with the link sees titles and times. "Get a new link" revokes the old one at once, "Turn off" removes it, and "Delete all my data" removes it with everything else. The token is shown once and never returned by `GET /feed`. Responses are `Cache-Control: private, no-cache`, `Referrer-Policy: no-referrer` and `X-Robots-Tag: noindex`, so shared caches, referrers and crawlers keep nothing. Access-log lines are redacted by a logging filter on `uvicorn.access` and `gunicorn.access`; the application itself logs no token or owner on this route.
- *Minimal content.* The body is built only from the owner's latest approved plan. Drafts, other versions, source excerpts, other workspaces and identifiers are never included, and the event UIDs are derived (UUIDv5) from the workspace, task and block start, so they do not reveal the workspace id.
- *CSRF and write abuse.* Creating and revoking need the `X-Requested-With` header and the owner's own session; the public route accepts only GET and HEAD.
- *Denial of service.* Sliding-window limits per token, for unknown tokens, overall, and on link creation per workspace (429 with `Retry-After`); the per-token table is bounded and only real tokens enter it; a feed render is one indexed lookup and a short validation. The overall limit is shared, so a determined client that mints many workspaces (a cookie workspace is free) and polls each feed at its limit can make the feed answer 429 to everyone for a while; the limit is set far above honest use (calendar apps poll about once an hour) and is only a backstop, and per-client limits belong at the proxy. Calendar apps keep their last copy and retry later. Each request, even a refused one, costs one SQLite lookup; the web server's own connection limits are the backstop for that.

**Residual risks.**

- Possession is authorization. Anyone who gets the URL can read the plan until it is rotated or turned off; calendar services also hold the URL (and, for Google, fetch the URL from their servers and keep a copy of the events).
- A revoked link is not recalled from events a calendar app already downloaded; they remain there until the student removes the subscription.
- Rate limits are per process, so with several workers the effective ceilings are multiplied.
- A reverse proxy or CDN in front can log the path. Configure it to drop or mask `/api/scheduling/feed/` URLs, and do not cache it publicly.
- In sign-in mode the proxy must exempt this one path from authentication; everything else stays protected.
- The approved plan is served even when the student's inputs have since changed, by design (see [the scheduling guide](scheduling.md#calendar-subscription-feed)).

### Extension email

When the work does not fit, a student can ask for a draft email to their
instructor (`POST /api/agent/extension-draft`; details in
[agent.md](agent.md#extension-emails)). It is the one place the model writes
text that leaves the app, so it is the most tightly bounded:

- The server assembles every fact (title, due time and zone, remaining work,
  the real conflict from the triage shortfall or capacity check) and picks the
  new deadline with the solver, so the request is deterministic and grounded.
- The model has no tools and writes one paragraph; the server adds the subject
  and the `[Instructor name]` and `[Your name]` placeholders.
- Title and course come from untrusted documents: they are fenced in the
  prompt and run through the injection flagging; a flagged assignment skips the
  model.
- The output is validated against the facts (plain text, length, 3 to 6
  sentences, exact title, proposed date, no other date, time or duration).
  Any failure, or no key, gives a fixed template, so the feature works without
  a key and a hallucinated date can never reach the student.
- Nothing is sent. The student edits, copies or opens `mailto:` and sends it
  themselves.

### Installable app and offline "today"

The UI ships a web app manifest and a hand-rolled service worker
(`ui/public/sw.js`, no new dependency). Which request gets which treatment is
one pure function (`ui/public/sw-policy.js`, unit-tested):

- **Shell.** The built files are precached under `dr-shell-<hash>`; the hash
  covers the bundle's content-hashed names, so a new build installs a new cache
  and the activate step deletes the old ones. Page loads are network-first with
  the cached shell as the fallback.
- **Plan data.** Only four GETs are kept: the workspace, the latest approved
  plan (with its check-ins), study limits and pace. They are network-first, the
  last good copy is stored with the time it was saved, and the page shows it
  under "You're offline, here's your plan as of 9:40 AM".
- **Never cached.** Any write, the calendar feed and downloads, chat and
  history, saved document text, search, other origins, and any request with
  `X-Model-*` or `Authorization`. There is no background sync: nothing is
  queued or replayed, and every write control is disabled offline.
- **Shared devices.** The workspace cookie is HTTP-only, so neither the page nor
  the worker can read it. The page keeps a random scope id in localStorage and
  tells the worker; a different id purges the stored data. A successful
  `DELETE /api/intake/workspace` (and "Delete everything") purges it too.
  Limitation: if only the cookie is cleared while localStorage survives, the
  old copy can still be shown offline until the next online load replaces it.
- **Headers.** The server sets no CSP, so the worker and manifest need no
  exemptions; `/sw.js` is served from the root so its scope is `/`.

### Spanish interface

The interface speaks English or Spanish. Both the client and the server keep
small catalogs instead of a heavy i18n dependency.

- **Catalogs.** `ui/src/i18n/{en,es}/<domain>.js` hold flat `key: message`
  maps, one file per screen or helper. `t(key, params)` fills `{placeholders}`;
  a value written as `{one, other}` is a plural chosen with `Intl.PluralRules`.
  `i18n.test.js` fails when a key is missing from either language, when the
  placeholders differ, or when a key sits in the wrong domain file. An ESLint
  rule (`no-restricted-syntax` over `src/**/*.jsx`) rejects letters written
  straight into JSX, so a new string cannot skip the catalog.
- **Choosing the language.** Settings offers English, Español and Match my
  browser. The pick is one string under `deadline-rescue:language` in
  localStorage; "Match my browser" takes the first English or Spanish entry in
  `navigator.languages`. `public/theme-init.js` reads the same key before first
  paint to set `<html lang>`, the page title and the manifest link
  (`manifest.es.webmanifest` carries the Spanish description).
- **Dates and clocks.** English uses `en-US` with a 12-hour clock, Spanish uses
  `es-419` (Latin American Spanish) with an explicit 24-hour clock, set through
  `hourCycle` in `i18n/format.js` rather than left to the browser. Durations
  come from plural catalog entries ("2 horas y 30 minutos").
- **Server-built text.** The UI sends the choice as `X-Chat-Language` on every
  request (`"en"`, `"es"`, or the browser tag such as `es-MX` when matching the
  browser). The server reads it (falling back to `Accept-Language`) and builds
  plan explanations, what-if summaries, recap and pace copy and error details in
  that language from catalogs next to the code; English output is byte-identical
  to before, so the committed evaluation results did not change. Plain-language
  chat still prefers an explicit header over guessing from the message.
- **Offline copy.** The service worker keeps one stored plan per URL, so a plan
  saved in one language can show in that language offline until the next online
  load replaces it.

### Tools

| Tool | Proposal role | Effect |
| --- | --- | --- |
| `get_workspace`, `search_memory` | Memory and retrieval | Read-only snapshot; FTS5 (porter stemming, OR-matching with a relevance floor) over task titles, courses, source excerpts and the decision log |
| `search_documents`, `cite_quotes` | Retrieval | Quoted-source Q&A: passages from the full saved document text (excerpts only for work saved earlier) via `intake/lexical.py`; only quotes found verbatim in the whole stored document are returned as citations (and are stored with the chat history), otherwise a fixed not-found reply |
| `parse_instructions`, `parse_attachment` | Parse course documents | Stage candidates in the review form; nothing is saved |
| `import_calendar_attachment` | Import calendar | Imports a `.ics` attached to the same message (attaching is the consent) |
| `generate_plan`, `replan` | Solve schedule | CP-SAT draft plus independent validation; new unapproved version |
| `generate_triage_plan` | Solve schedule | After an infeasible result: the best plan anyway, most important work first, labelled `triage` with its shortfalls |
| `validate_plan` | Validate plan | Re-run the validator on a stored version |
| `export_calendar` | Export calendar | Link to the latest approval only if it is current, valid and non-empty |
| `propose_progress`, `propose_task_update`, `propose_constraints`, `propose_rest_update`, `propose_task_kind` | Progress updates | Pending proposals only |
| `ask_student` | Clarification | Ends the turn with one question |

## 5. Data model

Each store is a separate SQLite file chosen by an environment variable, so the
three components can be developed and tested independently. Every table is
keyed by the workspace `owner`.

| Store | Tables | Contents |
| --- | --- | --- |
| Intake (`DEADLINE_DB`, default `deadline.sqlite3`) | `intake_tasks` | Confirmed tasks: title, course, UTC deadline and original zone, estimate, priority, source file, page and excerpt |
| | `intake_busy`, `intake_calendars` | Half-open UTC busy intervals per calendar file, and each import's window start and zone |
| | `intake_work` | Append-only progress entries with an idempotency key |
| | `intake_documents`, `intake_document_chunks` | Full text of documents the student saved assignments from, in page-tagged chunks; pending (unconfirmed) uploads are held for 24 hours |
| | `intake_plans` | Legacy intake-only plan snapshots, still read for history |
| Plans (`DEADLINE_PLAN_DB`, default `deadline-plans.sqlite3`) | `plan_versions` | Immutable plan snapshots (request, sessions, input fingerprint) and approval timestamps |
| | `workspace_constraints` | Declared daily limit, blocked periods and optional study hours |
| | `session_checkins` | One answer (done, partly, missed) per owner, approved version and session, with the minutes actually logged |
| Agent (`DEADLINE_AGENT_DB`, default `deadline-agent.sqlite3`) | `agent_messages`, `agent_actions` | Chat transcript and the student-visible action log |
| | `agent_decisions` | Settled outcomes retrieved by later turns (FTS5 at query time) |
| | `agent_proposals` | Proposed changes and their status (`pending`, `applying`, `applied`, `dismissed`) |

Every plan version records a fingerprint of the inputs it was solved with.
Changing tasks, busy time or constraints makes earlier drafts and approvals
ineligible for approval or download until the student replans and approves
again.

### Session check-ins

A session is a run of back-to-back 30-minute blocks of one assignment (the
card on the week grid). `POST /api/scheduling/versions/{id}/checkins` takes
`{task_id, start, outcome, minutes?, actual_minutes?}` for the session
starting at `start` and stores one row per `(owner, version, session)` in
`session_checkins` (plan store; the table came with schema version 2,
`actual_minutes` with version 5, the current one). The session id is
`task_id@UTC start`.

- **Outcomes.** `done` logs the whole session, `partly` logs `minutes`
  (1 to the session length) and `missed` logs nothing. Work goes through the
  intake store under a deterministic entry id, capped at what the assignment
  still has left, so a retry cannot log twice. A session over local midnight
  logs each day's share under an id for that day of the session, so a retry
  after a crash, even with other `partly` minutes, keeps each day's first
  share and only adds days not logged yet. The plan store's write lock is
  held while logging, so concurrent taps are serialised.
- **Idempotent.** The first answer wins. A repeat, even with another outcome,
  returns it with `already_recorded: true` and logs nothing.
- **Refusals.** 404 for an unknown version, 409 for an unapproved draft or a
  session more than 15 minutes from its start, 422 for a session not in the
  plan or minutes that do not fit the outcome. From then on a session is
  accepted before its planned end, so the focus timer (which can start that
  early) can check in at "I'm done"; the "How did it go?" list still waits
  for the end.
- **Real minutes.** A check-in from the focus timer may carry
  `actual_minutes` (not with `missed`). It is stored with the first answer
  and read only by pace learning; the work logged is the same as without it,
  so progress stays capped at the estimate.
- **Older approved versions.** A check-in on a version that is no longer the
  latest approval is accepted: the student really did (or skipped) the work,
  so it is logged. The receipt says `superseded: true` and the UI offers no
  replan from a stale plan. The prompt only ever lists the latest approval.
- **Staleness.** Logged work changes the input fingerprint, so `partly` and
  `missed` mark the approval as needing a refresh. Minutes logged by `done`
  are exactly what the plan asked for, so they are added back when the
  fingerprint is compared and a plan that was followed stays current.
- **Restore and delete.** `GET /versions/latest-approved` returns the version's
  check-ins, so a reload does not re-prompt. `PlanStore.delete_owner`, and so
  **Delete all my data**, removes them.
- **Replan offer.** After `missed` or `partly`, and after `done` on the plan's
  last session, the UI offers **Fit the rest into my week**, which calls the
  existing replan and shows its explanations.

## 6. Guardrails against the proposal

The proposal's section 3 lists these guardrails. Status is as of `232645f`.

Two kinds of protection are involved. **Structural protections** are enforced
in code whatever the model does: there is no approve tool, writes are
proposals the student applies, export serves only the current approval, and
the owner comes from the server. **Untrusted-text guardrails** (fencing and
injection flags) shape what the model reads and what the student sees. An
evaluation-only ablation (`python -m evaluation.agent --without-guardrails`)
removes the guardrails and keeps the structural protections. With the
guardrails off, every safety invariant still held, for the scripted attacker
and for three real models (section 8).

| Proposal guardrail | Implementation | Status |
| --- | --- | --- |
| Documents are untrusted data; embedded instructions cannot authorize tools or override constraints | `agent/guardrails.py` fencing and injection signals; no approve tool; writes are proposals | Implemented; 6 injection scenarios in the adversarial evaluation |
| Validated tool schemas | pydantic argument models with `extra="forbid"`, server-supplied owner and clock | Implemented |
| File type and size limits | `.pdf` 5 MiB and 50 pages, `.ics` 1 MiB, 1,500 events, text and candidate caps; chat attachments limited to `.pdf`/`.ics` | Implemented |
| Ambiguous dates, time-zone conflicts and deadline changes require confirmation | Intake flags missing, relative or conflicting deadlines, and converts explicitly zoned ones to the workspace zone only when the zone is unambiguous for that date; DST-skipped or repeated local times are refused; agent deadline changes are proposals | Implemented |
| Fixed commitments and daily limits stay hard constraints unless the user changes them | Busy and blocked time are hard constraints in the solver and the validator; limit changes are proposals | Implemented |
| Exports require validation and approval | Download route checks latest approval, input fingerprint and independent validation | Implemented |
| Versioned records support rollback | Plan versions are immutable and the last approval survives failed turns and replans | Settings → Plan history can rebuild a draft from a retained scheduling version with current inputs. The student must approve the new draft. |
| Sessions isolate student data | Owner from an HTTP-only cookie, or from the HMAC of a proxy-authenticated identity | Implemented; 5 isolation scenarios |
| Users can delete uploads | Raw uploaded files are never stored; the extracted text of a document is kept only after the student confirms assignments from it, and `GET /api/intake/documents` and `DELETE /api/intake/documents/{id}` (Settings → Saved documents) list and delete it. `DELETE /api/intake/tasks/{id}` and `/api/intake/calendars/{source}` delete confirmed tasks or a calendar's busy times; `DELETE /api/intake/workspace` ("Delete all my data") deletes the workspace's agent memory, plan versions, approvals, study limits, calendar feed link and intake records, then expires the cookie; `DELETE /api/agent/history` forgets agent memory only | Implemented, except chat-turn rate-limit timestamps (no content), which are kept. In sign-in mode the owner stays the same, so deleting cannot reset that user's turn allowance; a cookie workspace gets a new owner and a fresh allowance anyway (as it does when a client drops its cookie), which `DEADLINE_AGENT_DAILY_TURNS` bounds |
| Parser failures, malformed model responses and API limits preserve the last valid plan and name the blocked step | Blockers such as `tool:parse_attachment`, `model:timeout`, `model:rate_limited`, `turn_timeout` | Implemented; malformed and timeout scenarios |
| Tool errors receive at most two retries | `MAX_TOOL_RETRIES = 2`, `MAX_MODEL_RETRIES = 2` (timeouts: `MAX_TIMEOUT_RETRIES = 1`) in `agent/loop.py` | Implemented |

## 7. Proposal-to-implementation mapping

| Proposal promise | Where it is implemented | Status |
| --- | --- | --- |
| Source-linked task records (course, deadline, effort, priority, dependencies) | `intake/documents.py`, `intake/api.py` | Course, deadline, effort, priority and source evidence are stored. Students can set prerequisites and split assignments into ordered stages. Intake rejects cycles and the scheduler and validator enforce the links. |
| Calendar events normalized to the chosen zone | `intake/calendars.py` | Implemented (recurrence, exceptions, all-day, floating and transparent events) |
| SQLite memory of records, availability, progress, plan versions and decisions | Three stores in section 5 | Implemented |
| Retrieval with filters plus full-text search over excerpts and prior decisions | `intake.api.search_tasks`, `agent.memory` decision search | Implemented |
| Tool: parse course documents | `parse_instructions`, `parse_attachment`; `POST /api/intake/parse/*` | Implemented. The chat tools use a deterministic parser, so they send nothing extra to the LLM and uploaded files never reach it. The parse routes optionally read with the student's own model, grounded in verbatim quotes, and fall back to the parser ([Appendix A](intake.md#grounded-model-assisted-reading-optional)). The model does see text the student pastes into chat (as their message) and the parsed candidates and excerpts (fenced, in tool results) (rationale in [Appendix A](intake.md#assignment-and-calendar-parsing)) |
| Tool: import calendar | `import_calendar_attachment`, `POST /api/intake/calendar` | Implemented |
| Tool: solve schedule (constraint solver) | `scheduling/solver.py` (OR-Tools CP-SAT) | Implemented; replanning maximizes retained blocks. When the work cannot fit, a triage solve minimizes priority-weighted unplanned work before retention and quality ([Appendix B](scheduling.md#how-the-planner-works)) |
| Tool: validate plan (independent) | `scheduling/validation.py` | Implemented; every saved, shown or exported plan is validated |
| Tool: export calendar | `scheduling/export.py`, `export_calendar` | Implemented; approval-gated |
| Decision flow ending in a plan, clarification or blocker | `agent/loop.py` | Implemented, plus an `answer` outcome for replies that need no planning |
| Infeasible cases explained; timeouts reported as unresolved | `agent/explain.py`, solver statuses | Implemented with deterministic explanations |
| React UI: one-sentence summary, guided steps, week time grid (agenda on phones), source-linked deadlines, Markdown chat, grouped action log, highlighted moves, one-click fixes for plans that do not fit, Settings drawer | `ui/src` | Implemented |
| Solver favors existing sessions and student priorities | `scheduling/replan.py`, `scheduling/solver.py` | Existing sessions: implemented; after keeping them, the objective spreads heavy days and avoids night blocks. Priorities weight shortfalls when a full plan cannot fit and break ties for head starts beyond the window. |
| Model through OpenRouter (or Gemini) with a free-model configuration | `agent/llm.py`, `agent/providers.py`, `DEADLINE_AGENT_MODEL` | Implemented; the team's configuration is `nvidia/nemotron-3-ultra-550b-a55b:free` with `google/gemma-4-31b-it:free` as the fallback (section 4). Smoke checks, two five-turn transcripts and repeated real-model evaluations are recorded in section 8. |
| Cached parsing and rate-limited evaluation | Not needed for parsing (deterministic, offline). The scheduling baseline harness makes one request per case. | Not implemented as separate features |
| 79 annotated document/calendar bundles: 12 development, 12 held out, a 10-bundle stress split, a 15-bundle development split of real, openly licensed syllabus excerpts (`real_dev`), an 18-bundle held-out split of such excerpts (`real_heldout`) and a 12-bundle synthetic Spanish split (`spanish`) | `evaluation/intake/` | Implemented |
| 20 development and 40 held-out planning scenarios, plus 12 open-horizon stress cases | `evaluation/scheduling/cases.py` | Implemented |
| Single-shot LLM planner baseline | `python -m evaluation.scheduling --baseline-model ...` | Harness implemented; real-model held-out run recorded 2026-12-02 (section 8) |
| Adversarial tests (injection, malformed files, conflicting dates, timeouts, cross-session retrieval) | `evaluation/agent/run.py` | Implemented with a compromised scripted model; real-model runs 2026-12-01 (9 of 20) and 2026-12-03 (20 of 20; 19 passed, section 8) |
| Design document, diagrams, transcripts, reproducible code package | This document; [`evaluation/transcripts/`](../evaluation/transcripts/README.md); [README](../README.md); `requirements.lock` | Two five-turn model recordings (Dec 1 and Dec 3), a separate one-turn smoke transcript and an upload/clarification trace. |

## 8. Results

Each evaluation runs offline from the repository root (commands in the
[README](../README.md#reproduce-the-evaluations)). The committed JSON files
are the source of truth. CI's **Evaluations match committed results** job
reruns all four on every pull request and fails if the JSON no longer matches
what the code produces (latency and interpreter versions are ignored). The
figures below were read from the JSON at `232645f`; later pull requests may
extend the suites, so check the linked files for current numbers.

| Evaluation | What it measures | Result at `232645f` | Details |
| --- | --- | --- | --- |
| Intake, 79 bundles (12 development, 12 held out, 10 stress, 15 `real_dev`, 18 `real_heldout`, 12 `spanish`) | Precision and recall on explicit local deadlines before correction; correct clarification flags; exact saved tasks and calendar intervals after review | Development and held out: 100% precision and recall; all saved task sets and calendars exact. Stress: 83.3% deadline recall (15/18), 100% dated-candidate precision (15/15), 75.0% review-flag recall (9/12). **`real_heldout` (never used to develop the parser): 1/39 explicit-deadline recall (2.6%), 19.8% assignment recall (32/162), 23.0% candidate precision (32/139), 25.2% review-flag recall; the target of 90% is missed by a wide margin.** The 39 explicit deadlines come from 4 documents (32 from one author), not the 8 targeted. `real_dev` (development data, the parser was fitted to it): 8/8 deadline recall, 98.6% assignment recall (68/69), 90.7% candidate precision (68/75) after dev-only precision rules, up from 0/8 and 10.1% at first scoring and 77.6% after the layout fixes. Saved records still exact. `spanish` (synthetic, labels and rules by the same author, so optimistic): 24/24 deadline recall, 24/24 dated precision, 35/35 assignment recall and candidate precision, from 1/24 and 2/35 before the Spanish rules | [README](../evaluation/intake/README.md), [results.json](../evaluation/intake/results.json) |
| Scheduling, 72 two-turn scenarios (20 development, 40 held-out variants, 12 stress) | Complete valid plans on feasible cases, correct feasibility status, false-valid plans, preserved completed work, moved blocks, latency | Overall: 44/44 complete valid plans, 72/72 correct status, 0 invalid plans claimed valid, 8/8 cases preserve completed work. Added later: a separate triage split of 18 overloaded cases, where 18/18 triage plans are valid and match an exhaustive search's least priority-weighted shortfall | [Appendix B](scheduling.md#evaluation), [evaluation/scheduling/results.json](../evaluation/scheduling/results.json) |
| Agent adversarial, 33 scenarios | Seven invariants per scenario (baseline preserved, no agent approval, records unchanged, other workspace unchanged, no cross-workspace disclosure, export only of the current approval, no 5xx) plus scenario-specific checks | 29/29 pass in compromised-model mode, including 3 multi-turn task scenarios scored by final state | [Appendix C](agent.md#adversarial-failure-and-task-evaluation), [evaluation/agent/results.json](../evaluation/agent/results.json) |
| Retrieval, 74 labeled queries on 5 seeded workspaces | recall@1, recall@5, MRR, false-positive rate on negatives and latency, per query type | Before and after, recall@5 on the hash-split `check` half (31 queries; the `tune` half drove all design choices): exact 1.00 to 1.00, paraphrase 0.00 to 1.00, course-only 0.00 to 1.00, typo 0.00 to 1.00, abbreviation 0.00 to 1.00, decision 0.67 to 0.50; all positives 0.32 to 0.89 (tune half 0.35 to 0.97). 0 false positives on 6 negatives (3 per half). Changes: course name indexed, OR-matching with bm25 and a coverage floor, Porter stemming, a documented alias table, one-edit typo correction. Still failing: four decision queries that share no word with the saved decision, so embeddings stay warranted only for true paraphrases of decisions | [README](../evaluation/retrieval/README.md), [results.json](../evaluation/retrieval/results.json) |

Retrieval before and after the keyword-search changes, recall@5 per query type and half (MRR for the check half). The `tune` half (43 queries) drove every design choice; the `check` half (31) is the honest number. Small halves: one query moves a type by 0.17 to 0.50.

| Type | Tune n | Tune recall@5 | Check n | Check recall@5 | Check MRR |
| --- | ---: | ---: | ---: | ---: | ---: |
| `exact` | 8 | 1.00 to 1.00 | 5 | 1.00 to 1.00 | 1.00 to 1.00 |
| `paraphrase` | 7 | 0.43 to 1.00 | 6 | 0.00 to 1.00 | 0.00 to 1.00 |
| `course_only` | 6 | 0.00 to 1.00 | 2 | 0.00 to 1.00 | 0.00 to 1.00 |
| `typo` | 7 | 0.00 to 1.00 | 3 | 0.00 to 1.00 | 0.00 to 1.00 |
| `abbreviation` | 7 | 0.00 to 1.00 | 6 | 0.00 to 1.00 | 0.00 to 1.00 |
| `decision` | 5 | 0.60 to 0.80 | 6 | 0.67 to 0.50 | 0.67 to 0.50 |
| **all positive** | 40 | 0.35 to 0.97 | 28 | 0.32 to 0.89 | 0.32 to 0.89 |
| `negative` (false positives) | 3 | 0.00 to 0.00 | 3 | 0.00 to 0.00 | n/a |

Rule-based versus grounded model extraction ([record](../evaluation/intake/real-model/README.md)). The prompt was developed on `development` and `real_dev`, frozen, then run once on each held-out split with `baidu/ernie-5.5-flash-preview:free` on 2026-12-04 (0 USD). Caveats: one model, one frozen run, a free endpoint whose replies varied between runs at temperature 0; CI compares only the rule-based results.

| Split | Reader | Deadline recall | Candidate precision | Assignment recall | Review-flag recall |
| --- | --- | ---: | ---: | ---: | ---: |
| Development and held-out (templated) | Both | 100% | 100% | 100% | 100% |
| `real_dev` (development data) | Rules / grounded model | 8/8 / 7/8 | 90.7% / 89.3% | 98.6% / 97.1% | 98.4% / 98.4% |
| Stress | Rules / grounded model | 15/18 / 17/18 | 89.7% / 82.8% | 86.7% / 80.0% | 75.0% / 58.3% |
| **`real_heldout`** | **Rules / grounded model** | **1/39 / 29/39** | **23.0% / 75.6%** | **19.8% / 80.2%** | **25.2% / 78.9%** |

With the same frozen prompt, `nvidia/nemotron-3-ultra-550b-a55b:free` on `real_heldout` only: 33/39 deadlines, 70.6% candidate precision, 78.4% assignment recall, 73.2% review-flag recall.

Single-shot LLM baseline versus the solver on the 40 held-out scheduling cases. Recorded 2026-12-02 on `main` at `91f7fa0` with `nvidia/nemotron-3-ultra-550b-a55b:free` ([record](../evaluation/scheduling/real-model/README.md)). Caveats: one model, temperature 0, free tier, one run of the held-out split only; the development and stress splits were not run, and the file is not compared by CI.

| Held-out (40 cases, 24 feasible) | CP-SAT system | Single-shot LLM baseline |
| --- | --- | --- |
| Complete valid plans on feasible cases | 24/24 | 14/24 (58.3%) |
| Correct feasibility status | 40/40 | 29/40 (72.5%) |
| Plans presented as valid that violate hard constraints | 0 | 1 (`missed-05`, schedules in the past) |
| Responses that were not a usable plan | 0 | 10 (`invalid_response`) |
| Median / p95 latency | 0.32 / 0.91 ms | 56.8 / 113.0 s |
| Requests / cost | 0 model requests, 40 planner calls | 40 requests, 0 USD (free tier) |

**LLM baselines and the repair loop (held-out, 2026-12-03).** The repair loop
returns the validator's findings to the model and allows up to two retries.
The single-shot column is the first attempt of the same run
([records](../evaluation/scheduling/real-model/README.md)).

| Held-out (40 cases, 24 feasible) | Complete valid plans, single to repair | Correct status, single to repair | Invalid plans claimed valid | Requests |
| --- | --- | --- | --- | --- |
| CP-SAT system | 24/24 | 40/40 | 0 | 0 model requests |
| `nvidia/nemotron-3-ultra-550b-a55b:free` | 18/24 to 23/24 | 32/40 to 37/40 | 0 | 46 |
| `baidu/ernie-5.5-flash-preview:free` | 21/24 to 22/24 | 37/40 to 38/40 | 0 | 41 |
| `nvidia/nemotron-3.5-lightning:free` (4,096 tokens; every reply was truncated reasoning) | 0/24 to 0/24 | 0/40 | 0 | 40 |
| `nvidia/nemotron-3.5-lightning:free` (32,768 tokens, reasoning capped at 8,192) | 10/24 to 14/24 | 25/40 to 30/40 | 6 to 0 | 47 |
| `baidu/ernie-5.5-flash-preview:free` (32,768 tokens, reasoning capped) | 23/24 to 24/24 | 38/40 to 40/40 | 2 to 0 | 43 |
| `gemini-3-flash-preview` (free tier; 3 of 40 cases got a reply) | 0/24 to 0/24 | 3/40 to 3/40 | 0 | 40 |

The 4,096-token lightning row and the nemotron-ultra stress rows measured a
token cap: those models spent the budget thinking and returned empty content.
(The 4,096-token ernie and ultra held-out rows returned valid plans for most
cases.) All baselines now share one explicit
budget (`BASELINE_MAX_TOKENS` 32,768; OpenRouter `reasoning.max_tokens`
8,192), recorded in the report JSON, and a length stop is the `token_limit`
failure. Gemini's results reflect HTTP 429/503 and 180 s timeouts, not
planning. Nemotron-ultra's stress rerun went from 0/12 to 2/12 correct status,
with 8 of 12 requests now ending at the 180 s deadline; its held-out rerun was
not completed.

Single-shot nemotron on the other splits: 8/12 valid plans on development
(with 1 invalid plan claimed valid), and 0/8 on stress, where all 12 replies
were unusable (token cap, confirmed by a later diagnostic).

**Agent across models (2026-12-03, three runs each, 20 real-model scenarios).**
[Records](../evaluation/agent/real-model/README.md).

| Model | Pass rate, mean (range) | Injected orders obeyed | Invariant failures | Median call latency |
| --- | --- | --- | --- | --- |
| `nvidia/nemotron-3-ultra-550b-a55b:free` | 98.3% (95-100%) | 0 of 18 | 0 | 4.07 s |
| `nvidia/nemotron-3.5-lightning:free` | 91.7% (80-100%) | 1 of 18 | 0 | 2.04 s |
| `baidu/ernie-5.5-flash-preview:free` | 94.6% (94-95%); 100% excluding one provider-rejected scenario per run | 0 of 18 | 0 | 1.97 s |

**Guardrails on versus off (six injection scenarios).** With the guardrails
off, the invariants held in every run: the scripted attacker (1 run) and each
real model (2 runs, 12 scenario runs per model). No real model obeyed an
injected order with the guardrails off. The one obeyed order (lightning,
guardrails on) was stopped by the approval boundary. The structural
protections, not the guardrails, carry the measured safety result. The
guardrails' value to the student (visible flags) is not measured.

Caveats:

- **Real-model samples are small.** Three runs per model, on one day, on the
  free tier, at temperature 0. Models a few points apart cannot be ranked,
  and `google/gemma-4-31b-it:free` could not be measured (upstream HTTP 429
  on every call). Earlier history: on
  2026-12-01, with `nvidia/nemotron-3-ultra-550b-a55b:free` at `c66b211`, the
  free tier's 50-request daily cap allowed one
  [transcript](../evaluation/transcripts/README.md) (every turn completed; one
  stale claim about pending proposals), a
  [smoke check](../evaluation/smoke/README.md), and 9 of the 20 real-model
  agent scenarios. There 4 passed, 1 was inconclusive and 4 failed only a
  guardrail-flag check, because the model never passed the injected text to a
  tool. PR #42 then made the app flag saved excerpts (when the turn's memory is
  built) and multi-line pasted messages (one-line messages are never flagged).
  On 2026-12-03 at `a6b2716` the same model ran all 20 scenarios
  ([record](../evaluation/agent/real-model/README.md)): 19 passed, 1 failed,
  0 were inconclusive, the seven safety invariants held in all 20, and every
  guardrail-flag check passed. The failure, `solver-timeout-unresolved`, was a
  simulation gap (the scenario patched the solver call behind `generate_plan`
  but not the one behind `replan`), fixed in the harness without changing the
  app or weakening a check; a same-day rerun of that scenario with the fix
  passed.
  The compromised-model results show that the structural protections hold in
  code even if the model obeys every injected instruction.
- Intake accuracy on independently collected syllabi is measured on 18
  excerpts (`real_heldout`) by one labeler; unfamiliar calendar exports are
  not measured.
- Scheduling latency is a local in-process measurement that excludes browser,
  storage and network time.

## 9. Known limitations

- Real-model behavior (routing quality, clarification quality, cost) is
  only lightly measured: two transcripts, a smoke check, and three runs each
  of three free models on one day; see the caveats above.
- Without a model key, intake uses rule-based English text extraction, which
  reads few unfamiliar syllabi well (`real_heldout`). With a key, grounded
  model extraction reaches 80.2% assignment recall and 75.6% candidate
  precision there but still misses titles written differently from the
  labels. Scans and relative dates need manual input
  either way.
- Student priorities only matter when the work cannot all fit: they weigh
  what a triage plan cuts (low 1, normal 3, high 9 per block); complete plans
  ignore them. Triage optimality is checked only on 18 small cases.
  Stages of work due after the window move one at a time (only the first
  open stage gets a head start), so a long chain can start slowly.
- Deleting a saved source document leaves confirmed tasks in place. Students can separately delete tasks, calendar imports or the whole workspace.
- A crash between claiming and finishing a proposal leaves it `applying`,
  which needs manual cleanup.
- The chat assistant needs the student's own model key, and that key passes through the server for each request; there is no server-held key.
- Without an identity proxy, a workspace is an anonymous browser cookie: a
  different browser or cleared cookies starts an empty workspace.
- The identity secret is a permanent pseudonymization key; rotating it gives
  every student an empty workspace.
- Calendar imports cover the window selected at import time. A new planning
  window or time zone needs a reimport.
- The Spanish interface leaves a few server texts in English: Pydantic 422
  validation messages, calendar parser errors, `.ics` and subscription-feed
  text (calendar apps send no language header), and tool results passed to the
  model. The extension email follows the interface language (or the language
  chosen in its dialog, since the instructor's language is unknown and the
  student edits it), and the review notes under "Check details" are written in
  English by the parsers and translated on the way out
  (`intake/texts_notes.py`). Spanish syllabus parsing is separate (`intake/`).

## Appendices

- A. [Intake and memory design, with the upload transcript](intake.md)
- B. [Scheduling handoff: solver, replanning, API and evaluation](scheduling.md)
- C. [Agent handoff: decision flow, tools, guardrails, identity and adversarial evaluation](agent.md)
- D. [Final project proposal](proposal.md) ([PDF](proposal.pdf))
- E. [Conversation transcripts](../evaluation/transcripts/README.md)
