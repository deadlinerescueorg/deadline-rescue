# Architecture

The canonical architecture overview for Deadline Rescue. It is the map; the
deeper design, threat models and results are in
[docs/design.md](docs/design.md), and each component has its own handoff
([intake](docs/intake.md), [scheduling](docs/scheduling.md),
[agent](docs/agent.md)).

Deadline Rescue turns course documents into a study plan the student approves.
Three FastAPI parts ([`intake/`](intake/), [`scheduling/`](scheduling/),
[`agent/`](agent/)) run in one server process and act for one workspace owner,
and each has its own SQLite file. The model only reads text and proposes.
Code does everything else: it computes dates, solves and validates the plan,
and gates approval and export.

## Contents

- [Components and request flow](#components-and-request-flow)
- [The planner](#the-planner)
- [The agent loop](#the-agent-loop)
- [Data and ownership boundaries](#data-and-ownership-boundaries)
- [Design decisions](#design-decisions)
- [Module map](#module-map)
- [Configuration](#configuration)
- [Deployment and CI](#deployment-and-ci)
- [Where to find more](#where-to-find-more)

## Components and request flow

`agent.api:app` is the deployable application. It adds the agent routes and
mounts `scheduling.api:app`, which mounts `intake.api:app` and the built React
UI (`ui/dist`). All three resolve the workspace owner through the same
`intake.api.workspace` dependency, so chat, intake, approval, replanning and
export always act on one workspace. `scheduling.api:app` serves the same app
without the chat agent, and `intake.api:app` serves intake alone.

```mermaid
flowchart LR
    subgraph Browser["Browser: React UI (ui/src)"]
        UI["Plan week grid, review drafts,<br/>chat, settings, check-ins"]
        Key["Student's own key<br/>(modelKey.js)"]
        PWA["Installable app, offline today<br/>(sw.js)"]
    end

    Proxy["Optional authenticating<br/>reverse proxy<br/>(DEADLINE_IDENTITY_HEADER)"]

    subgraph Server["uvicorn agent.api:app, one workspace owner"]
        Agent["agent.api: /api/agent<br/>turn loop, read-only tools,<br/>proposals"]
        Sched["scheduling.api: /api/scheduling<br/>solver, validator, approval, export"]
        Intake["intake.api: /api/intake<br/>parsers, confirmation, search"]
        Agent -- mounts --> Sched
        Sched -- mounts --> Intake
    end

    DB3[("deadline-agent.sqlite3<br/>chat, decisions, proposals")]
    DB2[("deadline-plans.sqlite3<br/>plan versions, approvals")]
    DB1[("deadline.sqlite3<br/>tasks, busy time, documents")]
    Agent --- DB3
    Sched --- DB2
    Intake --- DB1

    UI -- HTTPS --> Proxy --> Agent
    UI -. "direct, cookie workspace" .-> Agent
    Key -- "X-Model-Provider, X-Model-Name,<br/>X-Model-Key (per request)" --> Agent
    Agent -- "allowlisted endpoint only" --> LLM["Student's Gemini or<br/>OpenRouter model"]
    Intake -. "grounded extraction,<br/>student's key only" .-> LLM
    Sched --> Out["Approved plan: .ics download,<br/>secret-URL calendar feed"]
```

A typical session crosses the layers in this order:

1. **Add work.** The UI posts a PDF, pasted text or an `.ics` file to
   `/api/intake`. Parsers produce drafts (deadlines, estimates, busy times)
   with quotes and page numbers. Nothing is saved until the student confirms.
2. **Plan.** The UI asks `/api/scheduling` for a draft. The planner solves it,
   the validator re-checks it, and the result is stored as an immutable plan
   version with a fingerprint of its inputs.
3. **Approve and export.** Only the student's click approves a version. The
   `.ics` download and the calendar feed serve the latest approved version, and
   only while its inputs are unchanged and it still validates.
4. **Chat.** The UI posts to `/api/agent/chat` with the student's own model key
   in request headers. The turn loop lets the model call read-only tools and
   propose changes; the student applies a proposal, which goes through the same
   intake and scheduling writes as the UI and then replans.
5. **Disruption.** Check-ins, logged progress or new busy time make the
   approved plan stale. Replanning keeps usable blocks from the previous
   version, highlights what moved, and explains each moved session.

## The planner

[`scheduling/`](scheduling/) builds the plan. The model never places sessions.

```mermaid
flowchart LR
    In["Confirmed tasks, busy time,<br/>daily limits, rest rules"] --> Rules["Hard rules and soft costs<br/>(constraints.py, spacing.py)"]
    Rules --> Flow["Min-cost flow<br/>(no prerequisites)"]
    Rules --> Sat["CP-SAT<br/>(prerequisites, quality phase)"]
    Flow --> Draft["Draft plan"]
    Sat --> Draft
    Draft --> Val["Independent validator<br/>(validation.py)"]
    Val --> Ver["Immutable plan version"]
    Ver --> Gate["Approval gate<br/>(student click)"]
    Gate --> Exp["Export and feed<br/>(only approved and valid)"]
```

- **Solvers** (`scheduling/solver.py`). A min-cost flow (source, task, block,
  local day, sink) solves the whole model exactly when there are no
  prerequisites, and its maximum flow proves infeasibility. Otherwise CP-SAT
  solves it, with a quality phase and a complete valid hint if it runs out of
  time. A solver timeout is never reported as `infeasible`: the result is
  `feasible` if a complete valid plan is held, otherwise `unresolved`.
- **Validator** (`scheduling/validation.py`). A separate checker re-derives
  every hard rule (deadlines, busy time, daily limits, rest rules,
  prerequisites, completed work) from the plan alone. Solver output, replans
  and history rebuilds all pass through it. It shares no solving code with the
  planner.
- **Triage.** When the work cannot fit, a student (or the assistant) can ask
  for the best plan anyway: a draft that plans the most important work first,
  never breaks a hard rule, and names what gets less time or is skipped.
- **Soft preferences** rank below deadline safety: exam spacing, head starts
  for work due after the window, and contiguous sessions.
- **Replanning** (`scheduling/replan.py`) preserves completed work and keeps
  existing blocks where it can, then reports every change.

Details and the planning evaluation: [docs/scheduling.md](docs/scheduling.md).

## The agent loop

[`agent/loop.py`](agent/loop.py) runs one chat turn. It ends in exactly one of
four outcomes: `plan`, `clarification`, `blocker` or `answer`.

```mermaid
sequenceDiagram
    actor S as Student
    participant UI as React UI
    participant L as Turn loop (agent/loop.py)
    participant M as Student's model
    participant T as Tools (read-only)
    participant P as Proposals (agent/proposals.py)
    participant W as Scheduling and intake writes

    S->>UI: message, optional PDF or .ics
    UI->>L: POST /api/agent/chat with X-Model headers
    L->>M: prompt, memory fenced as untrusted data
    loop at most 8 steps, 90 s turn budget
        M->>L: tool call
        L->>T: run, owner and clock set by server
        T-->>L: result, fenced as untrusted data
        L->>M: fenced result
    end
    M->>L: proposed change
    L->>P: store proposal with the task revision seen
    L-->>UI: reply, citations and proposal card
    S->>UI: explicit Apply
    UI->>P: POST /api/agent/proposals/id/apply
    P->>W: write, then replan and validate
    alt task changed since the proposal
        W-->>UI: 409, nothing written, proposal retired
    else revision matches
        W-->>UI: validated draft, student approves it separately
    end
```

- **Bounded.** At most 8 model steps and a 90 second budget per turn, at most
  4 tool calls per reply, and at most 2 retries for a failing tool or a
  failing model call (1 for timeouts). A third tool failure ends the turn with
  a `tool:<name>` blocker. Constants live at the top of `agent/loop.py`.
- **Approval gate.** Tools read state or create proposals. There is no approve
  tool and no write tool, so a hijacked model cannot change a confirmed record
  or approve a plan. Tool arguments are pydantic models with `extra="forbid"`;
  the owner, clock and planning window come from the server.
- **Proposals.** A proposal records the task revision the student saw.
  Applying it returns 409 if the task changed since, so a stale proposal never
  overwrites newer edits.
- **Untrusted text is fenced.** Documents, memory and earlier replies reach the
  model only inside an `<untrusted_data>` envelope (`agent/guardrails.py`), and
  injection-like phrases are logged as `guardrail` actions.
- **Citations.** Syllabus answers use FTS5 retrieval over saved documents.
  `cite_quotes` drops any quote not found verbatim in the stored document, and
  a turn that searched documents but verified no quote gets a fixed "couldn't
  find it" reply.
- **Bring your own key.** The key travels in `X-Model-*` headers for one
  request, is never stored, and is checked against a provider allowlist
  (`agent/providers.py`). The server never uses a key from its environment for
  chat.
- **Failure policy.** A blocker never approves or replaces a plan, so the last
  valid approved plan survives every failed turn.

Details: [docs/agent.md](docs/agent.md) and the decision-flow section of
[docs/design.md](docs/design.md#4-agent-decision-flow).

## Data and ownership boundaries

Each store is a separate SQLite file chosen by an environment variable, so the
three components can be developed and tested independently. Every table is
keyed by the workspace `owner`.

| Store (variable, default file) | Holds |
| --- | --- |
| Intake (`DEADLINE_DB`, `deadline.sqlite3`) | Confirmed tasks, busy time, the append-only work log, saved document text in page-tagged chunks, calendar imports |
| Plans (`DEADLINE_PLAN_DB`, `deadline-plans.sqlite3`) | Immutable plan versions and approvals, declared constraints, session check-ins |
| Agent (`DEADLINE_AGENT_DB`, `deadline-agent.sqlite3`) | Chat transcript, action log, settled decisions, proposals |

Trust boundaries, from least to most trusted:

| Boundary | How it is constrained |
| --- | --- |
| Documents into the app | Size, page and event limits. Parsed into candidates the student must confirm. Pending text expires after 24 hours and is kept only once the student confirms assignments from it. |
| Document to the student's model (optional) | Only with a saved key. The model gets no tools, must quote the document verbatim, and dates still come from the built-in parser. Output is only drafts. |
| Model into the app | Validated tool schemas, no approve or write tool, writes are proposals. |
| Student clicks | Only these routes change confirmed records or approvals: confirm, Apply, Approve, Download. |
| Identity | A workspace is an HTTP-only `SameSite=Strict` cookie, or, behind an authenticating proxy, an HMAC of the proxy's identity header. The raw identity is never stored. |
| Calendar apps | One public read route, `GET /api/scheduling/feed/<token>.ics`. The token is a bearer secret stored only as a hash; unknown tokens get a uniform 404. |
| Workspaces | Every query is keyed by the server-derived owner. The adversarial evaluation checks that another workspace's records cannot be read, changed or disclosed. |

Every plan version records a fingerprint of the inputs it was solved with.
Changing tasks, busy time or constraints makes earlier drafts and approvals
ineligible for approval or download until the student replans and approves
again. **Delete all my data** removes the workspace from all three stores,
including the calendar feed link and check-ins. Full tables and threat models:
[docs/design.md](docs/design.md#5-data-model).

## Design decisions

- **The model only proposes.** A hijacked model cannot approve, export or
  silently edit.
- **Solve, then check independently.** A solver bug or stale plan cannot reach
  the student's calendar.
- **Extraction must quote.** A model item is kept only if its quote and date
  text occur in the document, and our own parser reads the date. A rules reader
  takes over if the model fails or no key is saved.
- **Rest rules are hard rules.** Days off, meal times and stop times are never
  free blocks, and the validator checks them too. Only an explicit "just this
  once" adds rest time back.
- **Exam spacing is soft.** It never changes which plans are valid.
- **What-if never writes.** The preview solves a proposed change and describes
  it; only the separate save writes, and it keeps the revision check.
- **Timer minutes never inflate progress.** The focus timer's real minutes feed
  pace suggestions and the weekly recap, apart from logged progress, which is
  capped at the estimate.
- **A date alone is an error, not midnight.** Deadline edits need a time, so the
  model must ask rather than guess.
- **Server text is localized, not model text.** The UI sends `X-Chat-Language`
  and every sentence the server writes for the student comes from an English
  and Spanish catalog, derived on each read rather than stored.

The reasoning and the proposal-to-implementation mapping are in
[docs/design.md](docs/design.md#6-guardrails-against-the-proposal).

## Module map

| Module | Responsibility |
| --- | --- |
| `agent/loop.py`, `agent/tools.py` | Bounded tool loop, read-only tools, memory prompt |
| `agent/guardrails.py`, `agent/proposals.py` | Fencing, injection signals, proposals and revisions |
| `agent/byok.py`, `agent/providers.py` | `X-Model-*` headers, provider allowlist |
| `agent/memory.py`, `agent/identity.py` | Chat and decision store, workspace owner |
| `intake/documents.py`, `intake/calendars.py`, `intake/when.py` | Document and calendar parsing, date parser |
| `intake/assisted.py` | Grounded model extraction with rules fallback |
| `intake/lexical.py`, `intake/library.py` | FTS5 retrieval over saved documents |
| `scheduling/solver.py` | Flow and CP-SAT planning |
| `scheduling/validation.py` | Independent plan checker |
| `scheduling/replan.py`, `scheduling/plan_store.py` | Replanning and versioned plan storage |
| `scheduling/constraints.py`, `scheduling/spacing.py` | Rest settings (hard), exam spacing (soft) |
| `scheduling/checkins.py`, `scheduling/pace.py`, `scheduling/recap.py` | Check-ins, pace suggestions, weekly recap |
| `scheduling/whatif.py` | Side-effect-free preview |
| `scheduling/export.py`, `scheduling/feed.py`, `scheduling/reminders.py` | `.ics` export, subscription feed, reminders |
| `ui/src`, `ui/public/sw.js` | React UI, themes, focus timer, offline today |
| `evaluation/` | Offline evaluations and dated real-model records |

## Configuration

The server needs no model key. Database paths are relative to the working
directory. The evaluation scripts read their provider key and model from a
git-ignored `.env`; load it with `set -a; . ./.env; set +a`, since nothing
loads it automatically. [`.env.example`](.env.example) lists the variables
with no values.

| Variable | Used by | Default | Meaning |
| --- | --- | --- | --- |
| `DEADLINE_DB` | intake | `deadline.sqlite3` | SQLite file for confirmed tasks, busy times and logged work |
| `DEADLINE_PLAN_DB` | scheduling | `deadline-plans.sqlite3` | SQLite file for plan versions, approvals and declared constraints |
| `DEADLINE_AGENT_DB` | agent | `deadline-agent.sqlite3` | SQLite file for chat, action log, decisions and proposals |
| `COOKIE_SECURE` | intake | unset | Set to `1` to mark the workspace cookie `Secure` (required behind HTTPS) |
| `DEADLINE_AGENT_PROVIDER` | evaluations only | `openrouter` | Model provider for the evaluation scripts: `openrouter` or `gemini`. The app ignores it for chat. |
| `OPENROUTER_API_KEY` | evaluations only | unset | OpenRouter credential for the evaluation, smoke and transcript scripts. Keep it in `.env` only. The app ignores it for chat. |
| `GEMINI_API_KEY` | evaluations only | unset | Google AI Studio credential for the same scripts. Keep it in `.env` only. The app ignores it for chat. See the [free-tier data note](docs/agent.md#using-gemini). |
| `DEADLINE_AGENT_MODEL` | evaluations only | unset (`gemini-3-flash-preview` for Gemini) | Tool-capable model ID for the evaluation scripts; students choose a model in Settings. |
| `DEADLINE_AGENT_DAILY_TURNS` | agent | unset | Server-wide cap on chat turns per day across all workspaces, on top of the per-workspace limits (6 a minute, 100 a day). Unset, malformed or non-positive means no shared cap. |
| `DEADLINE_AGENT_TIMEOUT` | agent | `30` | Seconds per model call. Values outside 0 to 120, or not numbers, fall back to 30. |
| `DEADLINE_DRAFT_TIMEOUT` | agent | `90` | Seconds for the extension-email draft's model call before the template is used. Outside 0 to 240 falls back to 90. |
| `DEADLINE_EXTRACT_TIMEOUT` | intake | `150` | Seconds for one grounded model extraction before the built-in reader is used. Outside 0 to 240 falls back to 150. |
| `DEADLINE_IDENTITY_HEADER` | agent | unset | Trusted header set by an authenticating reverse proxy, for example `X-Forwarded-User`. When set, cookies are ignored, and standalone `intake.api:app` and `scheduling.api:app` answer 503. |
| `DEADLINE_IDENTITY_SECRET` | agent | unset | HMAC key of at least 32 characters, used with the identity header. A permanent pseudonymization key: back it up and do not rotate it without migrating data. |

Read the [identity section](docs/agent.md#identity-and-workspaces) before
enabling the identity proxy. A student's own key has its own provider limits;
when one is hit, the turn ends with a `model:rate_limited` blocker. Approvals
never change, but work the turn already did stays (a draft, a pending proposal
or an imported calendar attachment) and the reply lists it.

## Deployment and CI

Deployment is one process: `python -m uvicorn agent.api:app` with the built UI
in `ui/dist`, three SQLite files, and optionally an authenticating reverse
proxy in front. Serve it over HTTPS and set `COOKIE_SECURE=1`. The calendar
feed only works with calendar services when the app is reachable at a public
HTTPS address.

**CI** (`.github/workflows/ci.yml`) runs on every push to `main` and every pull
request:

- lint and strict type checking (pre-commit hooks, gitleaks over full history,
  `mypy --strict`, lock-file check);
- tests on Python 3.11 to 3.14 with a coverage floor;
- the intake, scheduling, agent and retrieval evaluations, compared with the
  committed results (`scripts/compare_results.py` ignores latency fields and
  the version block, so any other difference is real drift);
- the UI's lint, tests and build;
- end-to-end browser tests of the demo scenarios (Playwright).

Other workflows: CodeQL for Python, JavaScript and Actions (`codeql.yml`),
dependency review (`dependency-review.yml`), a weekly audit of the pinned lock
and npm packages (`audit.yml`), and OpenSSF Scorecard (`scorecard.yml`).
Dependabot opens grouped updates every Monday for the ranged
`requirements*.txt` files, so a Dependabot Python PR fails CI until
`requirements.lock` is regenerated:

```sh
uv pip compile requirements-dev.txt -o requirements.lock --python-version 3.11 --universal --generate-hashes
```

**Merging.** Two rulesets in `.github/rulesets/` decide when a pull request can
merge. `main.json` requires pull requests and 12 passing checks: lint and type
check, tests on Python 3.11 to 3.14, evaluations matching their committed
results, UI, E2E, the three CodeQL analyses and dependency review.
`code-scanning.json` blocks pull requests that introduce new high-severity
CodeQL alerts. Required checks match workflow job names, so rename a job only
together with the ruleset; the `required-checks` pre-commit hook catches
mismatches. CodeRabbit reviews pull requests (`.coderabbit.yaml`).

**Linters** are the pre-commit hooks in `.pre-commit-config.yaml`: ruff (lint
and format), gitleaks, markdownlint-cli2, a relative-link checker
(`scripts/check_markdown_links.py`), typos, yamllint, actionlint, zizmor,
shellcheck, Prettier and ESLint with strict accessibility rules for the UI,
and file-hygiene hooks. Fix findings at their cause; the repository does not
use `# noqa`, `type: ignore` or `eslint-disable`.

## Where to find more

| Topic | Document |
| --- | --- |
| Full design, threat models, results and limitations | [docs/design.md](docs/design.md) |
| Intake and memory | [docs/intake.md](docs/intake.md) |
| Planner, replanning and calendar export | [docs/scheduling.md](docs/scheduling.md) |
| Agent loop, tools, guardrails, identity | [docs/agent.md](docs/agent.md) |
| Evaluation protocols and results | [evaluation/](evaluation/) |
| Demo runbook | [docs/demo.md](docs/demo.md) |
| Who built what | [docs/contributions.md](docs/contributions.md) |
