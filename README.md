# Deadline Rescue

[![CI](https://github.com/deadlinerescueorg/deadline-rescue/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/deadlinerescueorg/deadline-rescue/actions/workflows/ci.yml)
[![CodeQL](https://github.com/deadlinerescueorg/deadline-rescue/actions/workflows/codeql.yml/badge.svg?branch=main)](https://github.com/deadlinerescueorg/deadline-rescue/actions/workflows/codeql.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/deadlinerescueorg/deadline-rescue/badge)](https://scorecard.dev/viewer/?uri=github.com/deadlinerescueorg/deadline-rescue)
![Python 3.11 | 3.12 | 3.13 | 3.14](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13%20%7C%203.14-blue)

Deadline Rescue is an LLM agent that helps students recover from disrupted
academic schedules. Students import assignments from course PDFs or pasted
instructions and fixed commitments from `.ics` calendars. They confirm each
deadline and effort estimate, then get a validated two-week study plan from a
constraint solver. When something changes ("I lost Thursday evening", "I
finished an hour of the lab"), they tell the chat assistant. It proposes the
change, the student applies it, and the plan is revised with each moved
session explained. The model chooses tools; code enforces scheduling
correctness, approval and export. This is the final project for COMS 4995-15,
Introduction to Designing LLM Agents (Fall 2026).

A calm, relief-first web app: add the work, check the details, get a plan.

- [Design document](docs/design.md): decision flow, guardrails, proposal
  mapping, results and limitations
- [ARCHITECTURE.md](ARCHITECTURE.md): components, request flow, planner, agent loop, CI
- [Final project proposal](docs/proposal.md) ([PDF](docs/proposal.pdf))
- Presentation slides ([PDF](docs/slides/deadline-rescue-slides.pdf), [PowerPoint](docs/slides/deadline-rescue-slides.pptx))

![The plan view: a one-line summary ("You're on track."), the next session and today's sessions next to the planning assistant](docs/screenshots/plan.png)

More screenshots are in the [visual tour](#visual-tour).

## Team

Trisha Raji Srikanth built the intake foundation, Yicheng Liu built the
scheduling core, and Kaitlyn Bassford built the agent, the UI, the integration
and the later features. Details and the git evidence are in
[docs/contributions.md](docs/contributions.md).

| Member | Role | Built | Handoff |
| --- | --- | --- | --- |
| Kaitlyn Bassford ([@dpologdvinity](https://github.com/dpologdvinity)) | Person 3: agent, UI, integration | The agent (turn loop, tools, guardrails, proposals, identity, bring-your-own-key chat), the React UI, integration of all three parts, the demo seeder, the agent and retrieval evaluations, the LLM scheduling baselines, the real-syllabus and Spanish intake splits, CI and repository settings, plus most later features (check-ins, pace learning, calendar feed, triage, Spanish, offline app) | [docs/agent.md](docs/agent.md) |
| Yicheng Liu ([@TIMETSS](https://github.com/TIMETSS)) | Person 2: scheduling | CP-SAT feasibility solver, independent validator, replanning, plan versions, approval and `.ics` export, the 60-scenario planning evaluation | [docs/scheduling.md](docs/scheduling.md) |
| Trisha Raji Srikanth ([@TrishaSrikanth-459](https://github.com/TrishaSrikanth-459)) | Person 1: intake and memory | Document and calendar parsing, review and confirmation, SQLite memory, plan history, the 24-bundle intake evaluation, the initial repository | [docs/intake.md](docs/intake.md) |

## Quick start

Requirements: Python 3.11 or newer (CI tests 3.11 to 3.14) and Node 24
(`ui/.nvmrc`). The server needs no model key.

```sh
git clone https://github.com/deadlinerescueorg/deadline-rescue.git
cd deadline-rescue
uv venv && source .venv/bin/activate      # or: python -m venv .venv && source .venv/bin/activate
uv pip install -r requirements.lock       # exact, hash-checked versions used by CI
                                          # (or: python -m pip install -r requirements.lock)
npm ci --prefix ui
npm run build --prefix ui
```

## Run the app

```sh
python -m uvicorn agent.api:app --reload
```

Open <http://127.0.0.1:8000>. The page opens on one sentence about where you
stand and follows three steps:

1. **Add work.** Paste assignment instructions or drop a course PDF, then
   select **Find assignments**. Optionally drop an `.ics` calendar so study
   time avoids your classes.
2. **Check details.** Only the fields that need you are highlighted (a
   deadline the text did not state clearly, a missing time estimate). Fix
   them and select **Save assignments**.
3. **Your plan.** Select **Make my plan**, then **Approve this plan** and
   **Download calendar (.ics)**, or subscribe to a private calendar link under
   **Settings → Calendar**.

The chat assistant is bring-your-own-key: each student pastes their own Gemini
or OpenRouter key under **Settings → Assistant**, and the browser sends it with
each chat request. The server never uses a key from its environment for chat.
Without a key the chat panel asks for one, and intake, planning, approval and
export all work. See [Bring your own key](docs/agent.md#bring-your-own-key).
Database paths, timeouts, identity-proxy and other settings are in
[Configuration](ARCHITECTURE.md#configuration).

### Talk to the agent

1. Open **Settings → Assistant**, choose Gemini or OpenRouter, paste your own
   key, select **Test key**, then **Save**. A free key from
   [Google AI Studio](https://aistudio.google.com/apikey) works.
2. Type in the **assistant** column, for example:
   - "When is Problem Set 3 due?" (searches saved records)
   - "I missed yesterday's session on Problem Set 3" (proposes a progress
     change; nothing is saved until you select **Apply**)
   - "Approve my plan and export my calendar" (refused: only the
     **Approve this plan** button approves, and export needs a current
     approved plan)
3. Expand **Action log** under a reply to see which tools ran.

For a workspace that already has assignments and a plan, use the demo
below and open `?demo=missed`.

## Run the demo

```sh
python -m scripts.demo --serve       # seed fresh throwaway databases and serve on :8000
python -m scripts.demo --rehearse    # headless check of the scenarios: prints 11 PASS lines
```

`--serve` prints one URL per scenario (a successful plan, recovery after a
missed session, and a plan that cannot fit) and the sample files to drag in.
It writes them to `demo-output/`, which is git-ignored. The full runbook is
[docs/demo.md](docs/demo.md).

## What it does

- **Intake.** Reads English and Spanish syllabi and `.ics` calendars into
  drafts you confirm. With your own key, a model may point at deadlines, but
  each must quote the document and its date still comes from the built-in
  parser. [docs/intake.md](docs/intake.md)
- **Planning.** A solver builds a two-week plan; an independent validator
  checks it; you approve it. Rest rules (days off, meals, a latest time) are
  hard. Exam prep is spread over several days. Large assignments can be split
  into ordered steps. [docs/scheduling.md](docs/scheduling.md)
- **When life happens.** One-tap check-ins, a focus timer, and replanning that
  keeps what it can and explains every moved session. When the work cannot all
  fit, it plans the most important work first and drafts an email asking the
  instructor for more time (you send it).
- **Try before you save.** A "what if" preview shows what a new limit or rest
  rule would change. Nothing is saved until you choose.
- **Chat assistant.** Plain-language updates become proposals that you apply.
  The assistant cannot approve a plan or export. It answers syllabus questions
  with verified quotes. [docs/agent.md](docs/agent.md)
- **Calendar.** `.ics` download or a private subscription link, with reminders.
- **Gentle by design.** Pace suggestions, a weekly recap, English and Spanish,
  light and dark themes with four palettes, an installable app that opens
  today's plan offline.

## Key results

Every evaluation runs offline with no model credentials, and CI reruns each
one on every pull request and fails if the committed results drift. The
[design document](docs/design.md#8-results) has the full results and caveats.

- **Agent adversarial:** 36/36 scripted scenarios (injection, isolation,
  malformed files, conflicting dates, timeouts, export and multi-turn tasks)
  against a compromised scripted model. The seven safety invariants also held
  in all 212 scenario runs of three free real models (2026-12-03).
  Results: [evaluation/agent/results.json](evaluation/agent/results.json).
- **Scheduling:** 72 two-turn planning scenarios plus triage, head-start, rest,
  exam and staged cases. In the held-out comparison the solver produced all 24
  feasible plans with 0 invalid plans claimed valid, while the free
  models produced 10 to 21 of 24 in single-shot mode (one model was rate
  limited and produced none).
  Results: [evaluation/scheduling/results.json](evaluation/scheduling/results.json).
- **Intake extraction:** 79 annotated bundles. The honest headline is that the
  built-in English parser reaches only 1/39 explicit-deadline recall on 18 real
  held-out syllabus excerpts, far below the 90% target; with a student's own
  model and the quoting rule it reaches 29/39. Templated splits score 100%.
  Details: [evaluation/intake/README.md](evaluation/intake/README.md).
- **Retrieval:** 74 labeled queries; recall@5 rose from 0.32 to 0.89 on the
  held-out check half after the retrieval changes.
  Details: [evaluation/retrieval/README.md](evaluation/retrieval/README.md).

Real-model runs use free models, are not deterministic, and are recorded
separately; they are small samples and cannot rank models a few points apart.

## Reproduce the evaluations

From the repository root, with the quick start environment active. Each
offline evaluation prints or writes JSON, and `scripts.compare_results`
diffs it against the committed results as CI does (it ignores latency fields
and the version block, so any other difference is real drift):

```sh
python -m evaluation.intake.run > /tmp/intake.json
python -m scripts.compare_results evaluation/intake/results.json /tmp/intake.json
python -m evaluation.scheduling --output /tmp/scheduling.json
python -m scripts.compare_results evaluation/scheduling/results.json /tmp/scheduling.json
python -m evaluation.agent --output /tmp/agent.json
python -m scripts.compare_results evaluation/agent/results.json /tmp/agent.json
```

Model-backed runs need a provider key in `.env` and use free-tier or paid
quota; see [docs/agent.md](docs/agent.md) and [evaluation/](evaluation/).

## Repository map

| Path | Holds |
| --- | --- |
| [`agent/`](agent/) | Chat agent: turn loop, tools, guardrails, proposals, memory, identity, model providers. `agent.api:app` is the full application |
| [`scheduling/`](scheduling/) | Solver, independent validator, replanning, plan store, check-ins, `.ics` export and feed. `scheduling.api:app` mounts intake |
| [`intake/`](intake/) | PDF, text and `.ics` parsing, confirmation, SQLite memory, search. `intake.api:app` serves the built UI |
| [`ui/`](ui/) | React 19 and Vite front end; unit tests under `ui/src/`, browser tests under `ui/e2e/` |
| [`evaluation/`](evaluation/) | Intake, scheduling, agent, retrieval, smoke and transcript evaluations, with committed results |
| [`scripts/`](scripts/) | Demo seeder, evaluation drift checker, repo checks, publishing helpers |
| [`examples/`](examples/) | Sample assignment PDF and text and a class calendar |
| [`docs/`](docs/) | Design document, handoffs, proposal, demo runbook, slides, screenshots |
| [`.github/`](.github/WORKFLOWS.md) | CI workflows, repository rulesets, Dependabot |

Top-level files: [`ARCHITECTURE.md`](ARCHITECTURE.md), `requirements.lock`
(exact versions used by CI, generated), `requirements-dev.txt`,
`pyproject.toml` (ruff, mypy, pytest settings), `.env.example`
(variable names, no values) and [`SECURITY.md`](SECURITY.md).

## Documentation

| Document | Contents |
| --- | --- |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Components, request flow, planner, agent loop, data boundaries, configuration, CI |
| [docs/design.md](docs/design.md) | System design document: guardrails, threat models, results, limitations |
| [docs/intake.md](docs/intake.md) | Intake and memory design |
| [docs/scheduling.md](docs/scheduling.md) | Solver, API, replanning, features, evaluation |
| [docs/agent.md](docs/agent.md) | Decision flow, tools, guardrails, identity, adversarial evaluation |
| [docs/demo.md](docs/demo.md) | Live demo runbook |
| [docs/contributions.md](docs/contributions.md) | Who built what, with git evidence |
| [docs/proposal.md](docs/proposal.md) | Final project proposal ([PDF](docs/proposal.pdf)) |
| [docs/slides/](docs/slides/deadline-rescue-slides.pdf) | Presentation slides ([PowerPoint](docs/slides/deadline-rescue-slides.pptx)) |
| [ui/README.md](ui/README.md) | Web interface: development server, layout, checks |

## Visual tour

All screens come from the offline demo seed at its frozen clock (Dec 7, 2026,
10 AM, no model key, no personal data). Regenerate them after a UI change with
`CAPTURE_SCREENSHOTS=1 npx playwright test e2e/capture-screenshots.spec.js` in
`ui/`, then `../scripts/optimize-screenshots.sh` (the header of
`ui/e2e/capture-screenshots.spec.js` has the details).

| | |
| --- | --- |
| ![The plan view with its one-line summary and today's sessions](docs/screenshots/plan.png) | ![About this plan: one line for every session that was added or moved, above the week grid](docs/screenshots/about-this-plan.png) |
| **Relief first.** One calm line, the next session and today's list. | **No silent changes.** Every added or moved session is explained. |
| ![The what-if preview in Settings: what a rest rule would change, with nothing saved yet](docs/screenshots/what-if.png) | ![A plan that does not fit: the best plan, what gets less time, and a ready-made email asking the instructor for more time](docs/screenshots/triage-email.png) |
| **Try before you save.** Preview a rule; nothing changes until you choose. | **When it cannot all fit.** It says what gets less and drafts the email; you send it. |
| ![The focus timer: a large calm clock, Pause and I'm done](docs/screenshots/focus-timer.png) | ![The weekly recap: one gentle sentence about the week above the weekly schedule](docs/screenshots/weekly-recap.png) |
| **Focus timer.** A quiet clock; the real minutes help future plans. | **Weekly recap.** Real progress in one sentence, never a scolding. |
| ![Settings, Appearance: light, dark or system mode and four colour palettes](docs/screenshots/appearance.png) | ![The interface in Spanish with 24-hour times](docs/screenshots/spanish.png) |
| **Make it yours.** Light, dark or system, in four palettes. | **Español.** The interface and the plan explanations follow the language you pick (review notes on a new assignment and the extension email follow it too). |
| ![The plan view in dark mode](docs/screenshots/dark.png) | ![Phone: the approved plan at 390 px wide](docs/screenshots/phone.png) |
| **Dark mode** for late nights. | **On a phone**, with the planner and the assistant on two tabs. |

## Development

Run the same checks as CI before pushing:

```sh
uv venv && source .venv/bin/activate
uv pip install -r requirements.lock
npm ci --prefix ui
pre-commit install                        # linters run on each commit
pre-commit run --all-files                # run them all now (CI does this)

ruff check . && ruff format --check .     # Python lint and format
mypy                                      # strict type checking
pytest --cov                              # tests, fails below 96% coverage

cd ui
npm run lint && npm run format:check      # ESLint and Prettier
npm test && npm run build                 # Vitest and the production build
npx playwright install chromium           # once: the browser for end-to-end tests
npm run test:e2e                          # the demo scenarios in a real browser
```

The evaluations are rerun as in [Reproduce the evaluations](#reproduce-the-evaluations). CI, the required checks, the linters and how to
regenerate `requirements.lock` are in
[ARCHITECTURE.md](ARCHITECTURE.md#deployment-and-ci).

## Security

Documents and model output are treated as untrusted: the model has no approve
or write tool, changes are proposals the student applies, and exports need an
approval. Keys are never stored on the server, `.env` is git-ignored, and
secrets are scanned in CI. Report vulnerabilities privately as described in
[SECURITY.md](SECURITY.md).
