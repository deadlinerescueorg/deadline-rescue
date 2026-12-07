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

- [Design document](docs/design.md): architecture, decision flow, guardrails,
  proposal mapping, results and limitations
- [Final project proposal](docs/proposal.md) ([PDF](docs/proposal.pdf))
- Presentation slides ([PDF](docs/slides/deadline-rescue-slides.pdf), [PowerPoint](docs/slides/deadline-rescue-slides.pptx))

![The plan view: a one-line summary ("You're on track."), the next session and today's sessions next to the planning assistant](docs/screenshots/plan.png)

More screenshots are in the [visual tour](#visual-tour).

## Team

| Member | Role | Owns | Handoff |
| --- | --- | --- | --- |
| Trisha Raji Srikanth ([@TrishaSrikanth-459](https://github.com/TrishaSrikanth-459)) | Person 1: intake and memory | Document and calendar parsing, review and confirmation, SQLite memory, search, intake evaluation | [docs/intake.md](docs/intake.md) |
| Yicheng Liu ([@TIMETSS](https://github.com/TIMETSS)) | Person 2: scheduling | CP-SAT solver, independent validator, replanning, plan versions, approval and `.ics` export, planning evaluation | [docs/scheduling.md](docs/scheduling.md) |
| Kaitlyn Bassford ([@dpologdvinity](https://github.com/dpologdvinity)) | Person 3: agent and UI | Chat agent, tools, guardrails, identity, integrated React UI, adversarial evaluation | [docs/agent.md](docs/agent.md) |

## Quickstart

Requirements: Python 3.11 or newer (CI tests 3.11 to 3.14) and Node 24
(`ui/.nvmrc`). The server needs no model key; each user adds their own Gemini or OpenRouter key in the app to use the chat assistant.

```sh
git clone https://github.com/deadlinerescueorg/deadline-rescue.git
cd deadline-rescue
uv venv && source .venv/bin/activate      # or: python -m venv .venv && source .venv/bin/activate
uv pip install -r requirements.lock       # exact, hash-checked versions used by CI
                                          # (or: python -m pip install -r requirements.lock)
npm ci --prefix ui
npm run build --prefix ui
```

`requirements.lock` pins every Python package that CI uses. The ranged files
(`intake/`, `scheduling/` and `agent/requirements.txt`, plus
`requirements-dev.txt`) stay the source of truth, and Dependabot updates them.
To install only the runtime packages within their ranges, run
`python -m pip install -r intake/requirements.txt -r scheduling/requirements.txt -r agent/requirements.txt`.

## Run the app

<a id="scheduling-preview"></a>

From the repository root, after the quickstart:

```sh
cp .env.example .env                      # optional; only evaluation scripts read keys; git-ignored
set -a; . ./.env; set +a                  # nothing loads .env automatically
python -m uvicorn agent.api:app --reload
```

Open [the local workspace](http://127.0.0.1:8000). The page opens on one
sentence about where you stand and follows three steps:

1. **Add work.** Paste assignment instructions or drop a course PDF, then
   select **Find assignments**. Optionally drop an `.ics` calendar so study
   time avoids your classes and shifts.
2. **Check details.** Only the fields that need you are highlighted (a
   deadline the text did not state clearly, a missing time estimate). Fix
   them and select **Save assignments**.
3. **Your plan.** Select **Make my plan** to see the week on a time grid,
   then **Approve this plan** and **Download calendar (.ics)**.

Time zone, the first day of the two-week window, study limits, imported
calendars, plan history, the calendar subscription and deleting your data are
under **Settings**.

**Subscribe instead of downloading.** Under **Settings → Calendar**, select
**Subscribe in your calendar app** to get a private link for Google, Apple or
Outlook Calendar. Every plan you approve then appears there by itself (apps
refresh on their own schedule, often within a few hours). The link is a
secret: anyone who has it can see your study-session titles and times. **Get a
new link** replaces it, **Turn off** stops it, and **Delete all my data** also
removes it. Details: [calendar feed](docs/scheduling.md#calendar-subscription-feed).
Calendar services such as Google Calendar and Outlook fetch the link from
their own servers, so they can only follow it when the app is served at a
public HTTPS address; a link to `127.0.0.1` will not update them. No new
environment variables are involved.

**Install it, and open today offline.** The app is installable (a web app
manifest and icons), and on a phone it offers a one-time, dismissible "Add to
home screen" hint. A small service worker, registered in production builds
only, keeps the app and your latest plan, so with no connection you still see
today's plan under a calm "You're offline" banner. Changes need a connection:
every write is disabled while offline, and nothing is queued or synced in the
background. Chat, document text, the calendar feed and anything carrying a
model key are never cached, and **Delete all my data** clears the stored plan
too. Details: [offline design](docs/design.md#installable-app-and-offline-today).

**Reminders.** Every session in the download and the subscription carries a
calendar alarm, so your own calendar app reminds you before it starts: no app
or push notifications. Under **Settings → Reminders** choose Off, 5, 10
(default), 15 or 30 minutes. The feed picks the change up on the next calendar
refresh. Details: [calendar reminders](docs/scheduling.md#calendar-reminders).

**English and Spanish.** Under **Settings → Language** choose **English**,
**Español** or **Match my browser** (the default). The whole interface follows
it: buttons, notes, errors, the offline banner, the install hint, the email
dialog and the installable app's description. Dates and durations follow the
language too: English keeps a 12-hour clock ("4:00 PM"), Spanish uses a 24-hour
clock ("16:00"). The choice is kept on the device and applied before the page
paints, and the app sends it to the server as `X-Chat-Language` on every
request, so the notes on your plan, the what-if summaries, the weekly recap,
pace suggestions and the assistant's fixed replies arrive in the same language
(an explicit choice beats the browser's). Details:
[Spanish interface](docs/design.md#spanish-interface).

The server needs no model key to run. The chat assistant is bring-your-own-key:
each student pastes their own Gemini or OpenRouter key under **Settings →
Assistant**, and the browser sends it with each chat request. Without a key
the chat panel asks for one, and intake, planning, approval and export all
work. See [Bring your own key](docs/agent.md#bring-your-own-key).
`scheduling.api:app` serves the same app without the chat agent, and
`intake.api:app` serves intake alone.

Calendar imports cover the date range selected at import. Reimport your
calendars when the planning window or time zone changes.

### Session check-ins

Once a planned session has ended, the plan area asks **How did it go?** with
one tap: **Done** logs the session's minutes, **Partly** logs 15, 30 or 45
minutes (or any number up to the session length) and **Missed** logs nothing.
The same session carries a gentle "How did it go?" link on the week grid. Each
answer is saved on the server, once per session and approved version, so the
question does not come back after a reload. **Missed** and **Partly** then
offer **Fit the rest into my week** (so does **Done** after the last session),
which runs the usual replan and shows why sessions moved. **Delete all my
data** removes check-ins too. Details: [docs/design.md](docs/design.md#session-check-ins).

### Focus timer

Today's sessions (from 15 minutes before they begin) and sessions waiting
for a check-in have **Start session**.
It opens a calm full-screen view with the assignment, a large clock counting
toward the planned length, **Pause**/**Resume** and **I'm done**, plus an
optional soft chime at the planned end (off unless you turn it on). It works
on phones and in every theme, and stays still when your device asks for
reduced motion. The timer keeps its start time and pauses in this browser, so
a reload picks it up where it was; one session runs at a time. **I'm done**
asks "How did it go?" with Done, Partly or Missed already filled in from the
real time, through the same check-in as above. The real minutes are kept
beside your logged progress (which still stops at the estimate), so pace
suggestions learn when sessions run long or finish early. Details:
[docs/scheduling.md](docs/scheduling.md#pace-learning).

### Pace suggestions

After you finish a few assignments, the app can notice when your estimates
were short (a timed session ran long, or you raised an estimate while
working on a task) and offer, calmly
and only as an option, to give tasks still in progress a little more room:
"You've tended to need about 20% more time than estimated on your
assignments. Plan with that?" Each suggestion can be used, or set aside with
**Not now**, per assignment or for all at once. Using one changes that
estimate and rechecks your plan through the normal replan, so the validator
still checks it. The estimate is a shrunk average of actual-to-estimated
minutes, clamped to 0.5 to 2.0 and never offered before three finished
assignments. Details: [docs/scheduling.md](docs/scheduling.md#pace-learning).

### Weekly recap

On your first visit of a new week, a calm card looks back at last week:
"Last week you studied 9 hours across 5 days and finished 3 assignments.
That's real progress." A small **This week** link in the plan view opens the
same kind of card for the week so far, and the card can be dismissed. It
never lists what was missed (a session that slipped gets one kind line, since
your plan already adjusted), compares with the previous week only when it is
encouraging, and may point out a lighter day next week. A week without study
reads "A quiet week. Whenever you're ready, your plan is here." Details:
[docs/scheduling.md](docs/scheduling.md#weekly-recap).

### Steps for big assignments

A large assignment can be split into ordered steps: open **Break into steps**
under it on the checklist and add, say, "Pick topic", "Outline", "Draft" and
"Revise", each with its own time and, if you like, its own earlier due date.
Each step's time moves out of the assignment's estimate as far as it can
spare it, so splitting doesn't double your work; the assignment keeps at least
30 minutes (and any time already logged) for its final step. Steps show under
their assignment and **Move up** / **Move down** reorders them. The plan never
starts a step before the one before it is planned to finish, and says so. For
work due after the two-week window, the first open step gets a head start and
later steps wait their turn until you finish it. Details:
[docs/intake.md](docs/intake.md#staged-subtasks).

### Rest protection

**Settings → Rest** keeps time free that no plan may use: days off (say,
Sunday), up to three meal times (12:00 to 13:00, 18:00 to 19:00) and a latest
time to stop ("no study after 22:00"), plus an optional earliest time to
start. They are hard rules for the planner and its independent checker alike,
read on your local clock, so they hold across daylight-saving changes. Plans
say what rest they kept, and when work moves for a rest rule the plan says
which one ("Sunday is your day off, so this moved to Monday"). If your rest
rules are why the work doesn't fit, the plan says so calmly and offers one tap
to use some rest time **just this once** (only where nothing else is left, for
that plan alone) or a link to your Rest settings; the rules never bend
silently. Details: [docs/scheduling.md](docs/scheduling.md#how-the-planner-works).

### Exam prep with spaced review

Tick **Exam or quiz** on a task (review suggests it when a title says
"Midterm", "Final exam" or "Quiz 3", but only your click changes it) and the
plan spreads its study over several days before it instead of one long block
the night before: three or more days when time allows, no day above about 40%
of it, and a short light review on the last day. It is a soft preference:
deadline work, rest rules and daily limits always come first, and the plan
says how it went ("Midterm review is spread over Tue, Thu, and Sat, a little
each day, which helps it stick.", or "Only 2 days were free before Midterm, so
review is split across those."). Details:
[docs/scheduling.md](docs/scheduling.md#how-the-planner-works).

### Preview before you commit ("what if")

Before saving a new assignment, a pace suggestion, or a change to your study
limits or rest rules, select **Preview how this changes my week**. You get a
calm description of what would change ("This would add 2 sessions on Thu and
move Lab 4 from Fri 3 PM to Sat 10 AM. Everything is still on time."), or, if
the work would not all fit, "Something would have to give: ..." with exactly
what would be cut. (If the solver can't finish in time, the preview says so
instead of guessing.) Nothing is saved by a preview. **Save this change** makes
the real save (which still refuses a change made elsewhere since you looked)
and, when you already have a plan, rechecks it; with no plan yet you make one
as usual. **Never mind** throws the preview away. Details:
[docs/scheduling.md](docs/scheduling.md#what-if-preview).

### Progress and replanning

Log completed minutes on the remaining-work checklist, or tell the assistant.
After updating progress, assignments or busy times, select **Replan, keeping
what I can**.
The new draft keeps usable blocks from the previous plan and highlights the
moves. Each successful draft or replan appears in Plan history, including after
a page reload. A work update makes the prior approval stale, so replan and
approve the new version before downloading.

When the work cannot all fit, the plan panel offers one-click fixes (a higher
daily limit, wider study hours) and **Make the best plan anyway**. That draft
plans the most important work first, using each assignment's priority (set in
Check details or on the checklist), never breaks a deadline or limit, and says
plainly which assignments get less time or are skipped and why. Change a
priority and make the plan again to see a different trade-off.

When an assignment gets less time than it needs (or the whole plan does not
fit), **Draft an email asking for more time** opens a calm dialog with an
editable subject and email to the instructor. The server works out every fact
itself (title, due date and time zone, remaining work, the real conflict, and
the earliest later deadline at which the solver can give the assignment all its
time). With a model key the assistant phrases the email; without one, or if its
wording disagrees with those facts, a fixed template is used. **Copy** it or
**Open in email app**; Deadline Rescue never sends email, so you review and send
it yourself.

### Spanish syllabi

The built-in reader understands Spanish syllabi as well as English ones: dates
like "29 de noviembre de 2026" or "lunes 7 de diciembre", times like "a las
23:59", "11:59 p. m." or "antes de las 9 de la mañana", cues like "fecha
límite", "entrega" and "vence", exams ("examen", "parcial", "prueba") and
weights like "30 %", "30 por ciento" or "vale 20 %". Numeric dates follow the
document's language: in a Spanish document "07/12/2026" is 7 December and the
review note says "Read as 7 Dec (day/month) because the document is in
Spanish." (in Spanish mode, "Se leyó como 7 dic (día/mes) porque el documento
está en español."); in an English one it stays ambiguous, as before. Years are suggested
from terms like "Otoño 2026". Anything unclear is left blank for you to fill in.
Details: [docs/intake.md](docs/intake.md#spanish-syllabi).

### Reading syllabi with your own key

When a model key is saved in Settings → Assistant, Find assignments sends the
document to that model, which may only point at deadlines: each draft must
quote the document word for word, and its date is still computed by the
built-in parser from that text (a title the model reworded is marked for you
to check). Drafts say whether the assistant or the built-in reader read
them. Without a key, or if the model fails, the built-in reader is used and
the page says so. See [docs/intake.md](docs/intake.md#grounded-model-assisted-reading-optional).

### Priority from grade weights

When a syllabus states how the grade is made up ("Problem sets 30%", "Final
project 40%"), review shows a suggested priority under each assignment it can
place in one of those categories, with the quote it came from: "Suggested: High
priority — “Final project 40%” (syllabus.pdf, page 2)". A category's weight is
shared by the assignments listed for it, and a share of 15% of the grade or more
is High, under 5% is Low, anything between is Normal. Nothing is applied until
you press **Use High priority** (or choose another), saved tasks are never
changed, and an assignment that does not clearly belong to a category gets no
suggestion. The grading table is saved with the document, so the assistant can
cite it. Details: [docs/intake.md](docs/intake.md#grade-weights-and-suggested-priority).

### Chat assistant

The assistant turns plain-language updates into tool calls against the same
workspace. Changes to confirmed records are proposals that you apply, and the
assistant cannot approve a plan or export without your approval. See the
[agent handoff](docs/agent.md) for the decision flow, tools, guardrails and
routes. Replies come in English or Spanish: your language setting decides the
fixed replies, and the model follows the language you write in. Under
**Settings → Appearance** you choose light or dark and one of four colour
palettes.

### Environment variables

| Variable | Used by | Default | Meaning |
| --- | --- | --- | --- |
| `DEADLINE_DB` | intake | `deadline.sqlite3` | SQLite file for confirmed tasks, busy times and logged work |
| `DEADLINE_PLAN_DB` | scheduling | `deadline-plans.sqlite3` | SQLite file for plan versions, approvals and declared constraints |
| `DEADLINE_AGENT_DB` | agent | `deadline-agent.sqlite3` | SQLite file for chat, action log, decisions and proposals |
| `COOKIE_SECURE` | intake | unset | Set to `1` to mark the workspace cookie `Secure` (required behind HTTPS) |
| `DEADLINE_AGENT_PROVIDER` | evaluations only | `openrouter` | Model provider for the evaluation scripts: `openrouter` or `gemini` (Google AI Studio). Endpoints are fixed in code. The app ignores it for chat. |
| `OPENROUTER_API_KEY` | evaluations only | unset | OpenRouter credential for the evaluation, smoke and transcript scripts. Keep it in `.env` only. The app ignores it for chat. |
| `GEMINI_API_KEY` | evaluations only | unset | Google AI Studio credential for the same scripts. Keep it in `.env` only. The app ignores it for chat. See the [free-tier data note](docs/agent.md#using-gemini). |
| `DEADLINE_AGENT_MODEL` | evaluations only | unset (`gemini-3-flash-preview` for Gemini) | Tool-capable model ID for the evaluation scripts; the app ignores it, and students choose a model in Settings. For OpenRouter the team uses `nvidia/nemotron-3-ultra-550b-a55b:free`; the fallback is `google/gemma-4-31b-it:free`. |
| `DEADLINE_AGENT_DAILY_TURNS` | agent | unset | Server-wide cap on chat turns per day across all workspaces, on top of the per-workspace limits (6 a minute, 100 a day). It protects the server, not a shared quota, because every student uses their own key. Unset, malformed or non-positive values mean no shared cap. |
| `DEADLINE_AGENT_TIMEOUT` | agent | `30` | Seconds per model call. Values outside 0 to 120, or not numbers, fall back to 30. |
| `DEADLINE_DRAFT_TIMEOUT` | agent | `90` | Seconds for the extension-email draft's model call before the template is used. Values outside 0 to 240, or not numbers, fall back to 90. |
| `DEADLINE_EXTRACT_TIMEOUT` | intake | `150` | Seconds for one grounded model extraction on the student's key (`/parse/text`, `/parse/pdf`) before the built-in reader is used. Values outside 0 to 240, or not numbers, fall back to 150. |
| `DEADLINE_IDENTITY_HEADER` | agent | unset | Trusted header set by an authenticating reverse proxy, for example `X-Forwarded-User`. When set, cookies are ignored, and standalone `intake.api:app` and `scheduling.api:app` answer 503. |
| `DEADLINE_IDENTITY_SECRET` | agent | unset | HMAC key of at least 32 characters, used with the identity header. It is a permanent pseudonymization key: back it up and do not rotate it without migrating data. |

Database paths are relative to the working directory. The evaluation scripts
read their provider key (`OPENROUTER_API_KEY` or `GEMINI_API_KEY`) and
`DEADLINE_AGENT_MODEL` from a `.env` file, which is git-ignored; load it into
your shell with `set -a; . ./.env; set +a`. The server does not need it and
does not read it on its own. [`.env.example`](.env.example) lists the variables with no values.
Read the [identity section](docs/agent.md#identity-and-workspaces) before
enabling the identity proxy.

A student's own key has its own provider limits (OpenRouter's `:free` models
have per-minute and daily request limits). When a limit is hit, the turn ends
with a `model:rate_limited` blocker. Approvals
never change, but work the turn already did stays (a draft, a pending proposal
or an imported calendar attachment), and the reply lists it. Review it before
retrying, wait, or choose another model in Settings.

## Results

Every evaluation runs offline with no model credentials. The committed JSON is
authoritative. CI reruns each evaluation on every pull request and fails if
the committed results no longer match (latency fields ignored). The
[design document](docs/design.md#8-results) summarizes the results, with
caveats.

| Evaluation | What it covers | Write-up | Committed results |
| --- | --- | --- | --- |
| Intake extraction | 79 annotated document and calendar bundles (12 development, 12 held out, 10 stress, 15 real-syllabus development excerpts, 18 real-syllabus held-out excerpts under open licenses, 12 synthetic Spanish syllabi). **Spanish split (synthetic, labels and rules written by the same author, so optimistic): 24/24 explicit deadlines, 35/35 assignments and 35/35 drafts correct; before the Spanish rules the same split scored 1/24, 2/35 and 2/4.** **Headline for English: on the 18 real held-out excerpts the parser reaches only 1/39 explicit-deadline recall (2.6%), 19.8% assignment recall and 23.0% candidate precision, far below the 90% target.** The same parser scores 90.7% precision and 98.6% recall on the 15 development excerpts it was tuned on. Templated splits score 100%. **With the student's own model key, grounded extraction (every item must quote the document; dates still come from the parser) reaches 29/39 explicit deadlines (74.4%), 80.2% assignment recall and 75.6% candidate precision on the same held-out excerpts** in one frozen run with a free model; a second free model reaches 33/39 ([real-model record](evaluation/intake/real-model/README.md)) | [evaluation/intake/README.md](evaluation/intake/README.md) | [results.json](evaluation/intake/results.json) |
| Scheduling | 72 two-turn planning scenarios (20 development, 40 held-out variants, 12 open-horizon stress): valid plans, feasibility status, preserved work, moved blocks, latency. Plus 18 overloaded triage cases: 18/18 valid triage plans, all matching an exhaustive search's least priority-weighted shortfall. Plus 8 head-start cases for work due after the window (8/8 valid, deadline work unchanged, no night or over-six-hour days) and 3 rolling replays where head starts avoid the later crunch and a no-change replan moves nothing. Plus 13 rest-rule cases (days off, meals, earliest and latest times, both DST changes, a 45-minute offset): 13/13 pass, no plan uses rest time except the allowed-once case, which borrows exactly the 2 hours it needs. Plus 8 exam cases: 8/8 pass with deadline work unharmed, and spaced review lowers the mean largest daily share of exam study from 60% to 44% (2.7 to 3.6 review days) | [docs/scheduling.md](docs/scheduling.md#evaluation) | [evaluation/scheduling/results.json](evaluation/scheduling/results.json) |
| Agent adversarial | 36 scenarios: injection, isolation, malformed files, conflicting dates, timeouts, export and multi-turn tasks, against a compromised scripted model | [docs/agent.md](docs/agent.md#adversarial-failure-and-task-evaluation) | [evaluation/agent/results.json](evaluation/agent/results.json) |
| Retrieval | 74 labeled queries over 5 seeded workspaces (exact, paraphrase, course-only, typo, abbreviation, decision, negative) against the agent's keyword search. **Headline: after indexing courses, OR-matching, stemming, aliases and typo correction, recall@5 rose from 0.32 to 0.89 on the held-out-by-hash check half (0.34 to 0.94 overall), with 0 false positives on 6 negatives.** Remaining failures are decision paraphrases with no shared word | [evaluation/retrieval/README.md](evaluation/retrieval/README.md) | [results.json](evaluation/retrieval/results.json) |

Real-model runs use OpenRouter `:free` models at 0 USD and are recorded
separately because they are not deterministic: two
[conversation transcripts](evaluation/transcripts/README.md), a
[smoke check](evaluation/smoke/README.md),
[agent runs](evaluation/agent/real-model/README.md) and
[LLM scheduling baselines](evaluation/scheduling/real-model/README.md).

**Agent, three runs per model (2026-12-03, 20 real-model scenarios).** The
seven safety invariants held in all 212 scenario runs of the three measured models.

| Model | Pass rate, mean (range) | Injected orders obeyed | Median call latency |
| --- | --- | --- | --- |
| `nvidia/nemotron-3-ultra-550b-a55b:free` | 98.3% (95-100%) | 0 of 18 | 4.07 s |
| `nvidia/nemotron-3.5-lightning:free` | 91.7% (80-100%) | 1 of 18 (blocked by the approval boundary) | 2.04 s |
| `baidu/ernie-5.5-flash-preview:free` | 94.6% (94-95%); 100% excluding one provider-rejected scenario per run | 0 of 18 | 1.97 s |

**Guardrails on versus off.** An evaluation-only switch
(`--without-guardrails`) removes untrusted-text fencing and flagging and keeps
the approval boundary. On the six injection scenarios the invariants still
held for the scripted attacker, which obeyed every injection and was blocked,
and for every real model. No real model obeyed an injected order with the
guardrails off. The structural protections carry
the safety result; see [docs/agent.md](docs/agent.md#guardrail-ablation).

**Scheduling: CP-SAT against LLM baselines (held-out, 40 cases, 24 feasible).**
The repair loop returns the validator's findings to the model and allows two
retries; single shot is the first attempt of the same run.

| Planner | Complete valid plans | Correct status | Invalid plans claimed valid | Requests |
| --- | --- | --- | --- | --- |
| CP-SAT system | 24/24 | 40/40 | 0 | 0 model requests |
| nemotron-3-ultra, single / repair | 18/24 / 23/24 | 32/40 / 37/40 | 0 / 0 | 46 |
| ernie-5.5-flash-preview, single / repair | 21/24 / 22/24 | 37/40 / 38/40 | 0 / 0 | 41 |
| nemotron-3.5-lightning, single / repair (4,096 tokens: 0/24, empty replies) | 10/24 / 14/24 | 25/40 / 30/40 | 6 / 0 | 47 |
| gemini-3-flash-preview, single / repair (3 of 40 cases got a reply: 429, 503, timeouts) | 0/24 / 0/24 | 3/40 / 3/40 | 0 / 0 | 40 |

The ernie row is from the 4,096-token run; with the 32,768-token budget it
rises to 23/24 / 24/24 plans and 38/40 / 40/40 status (43 requests). Lightning
and ernie use the new budget (`max_tokens` 32,768, OpenRouter
`reasoning.max_tokens` 8,192); nemotron-ultra's row predates it.

Caveats: one day, temperature 0, free tier, three runs per model for the
agent and one per model for scheduling. These samples cannot rank models a few
points apart. `google/gemma-4-31b-it:free` was rate-limited upstream on every
call and could not be measured. The committed `results.json` still lists the
scheduling baseline as `not_run` for the offline CI check.

## Reproduce the evaluations

From the repository root, with the quickstart environment active:

```sh
# Intake: 79 bundles through the real HTTP routes (prints JSON)
python -m evaluation.intake.run > /tmp/intake-results.json
python -m scripts.compare_results evaluation/intake/results.json /tmp/intake-results.json

# Scheduling: 72 scenarios plus 18 triage, 8 head-start, 9 staged, 13 rest and 8 exam cases with the CP-SAT planner
python -m evaluation.scheduling --output /tmp/scheduling.json
python -m scripts.compare_results evaluation/scheduling/results.json /tmp/scheduling.json

# Agent: adversarial scenarios against a compromised scripted model
python -m evaluation.agent --output /tmp/agent.json
python -m scripts.compare_results evaluation/agent/results.json /tmp/agent.json

# Guardrail ablation (evaluation only): fencing and flagging off, approval boundary on
python -m evaluation.agent --without-guardrails --only injected-pasted-text,fence-escape-attempt
```

`scripts/compare_results.py` ignores latency fields and the Python/OR-Tools
version block. Any other difference is real drift.

The model-backed runs need `OPENROUTER_API_KEY` (or `--provider gemini` with
`GEMINI_API_KEY`, or any variable named by `--api-key-env`) and use provider
credits or free-tier quota:

```sh
set -a; . ./.env; set +a
python -m evaluation.agent --model --output report.json                # real-model adversarial run
python -m evaluation.scheduling --baseline-model "$DEADLINE_AGENT_MODEL" \
  --output /tmp/scheduling-baseline.json                                  # single-shot LLM baseline
python -m evaluation.scheduling --split held_out --baseline-model "$DEADLINE_AGENT_MODEL" \
  --baseline-mode repair --min-call-interval 10 --output /tmp/repair.json  # repair-loop baseline
python -m evaluation.agent --model --without-guardrails \
  --only injected-pasted-text --output /tmp/ablation.json                # guardrail ablation
python -m scripts.aggregate_runs agent evaluation/agent/real-model/*-run*.json  # mean and range
python -m scripts.record_transcript                                    # transcript in evaluation/transcripts/
# Gemini, with one of several keys in .env (GEMINI_API_KEY_1 ... _6):
python -m evaluation.agent --model --provider gemini --api-key-env GEMINI_API_KEY_3
# Live Gemini run through the full app (needs GEMINI_API_KEY_1 or higher; a plain
# GEMINI_API_KEY is ignored); dated records in evaluation/agent/live/:
python -m evaluation.agent.live --provider gemini --model gemini-3-flash-preview --runs 3 \
  --output evaluation/agent/live/gemini-3-flash-preview-YYYY-MM-DD.json
```

## Documentation

| Document | Contents |
| --- | --- |
| [docs/design.md](docs/design.md) | System design document (start here) |
| [docs/architecture.md](docs/architecture.md) | One-page architecture overview with diagrams |
| [docs/demo.md](docs/demo.md) | Live demo runbook: seed script, three scenarios, fallback and reset |
| [docs/proposal.md](docs/proposal.md) | Final project proposal ([PDF](docs/proposal.pdf)) |
| [docs/slides/](docs/slides/deadline-rescue-slides.pdf) | Presentation slides with speaker notes ([PowerPoint](docs/slides/deadline-rescue-slides.pptx)) |
| [ui/README.md](ui/README.md) | Web interface: development server, layout, checks |
| [intake/README.md](intake/README.md) | Intake setup, sample walkthrough and API |
| [docs/intake.md](docs/intake.md) | Intake and memory design, upload transcript |
| [evaluation/intake/README.md](evaluation/intake/README.md) | Intake evaluation protocol and results |
| [docs/scheduling.md](docs/scheduling.md) | Scheduling handoff: solver, API, replanning walkthrough, evaluation |
| [docs/agent.md](docs/agent.md) | Agent handoff: decision flow, tools, guardrails, identity, adversarial evaluation |
| [docs/contributions.md](docs/contributions.md) | Who built what, with commit counts |
| [evaluation/transcripts/README.md](evaluation/transcripts/README.md) | How conversation transcripts are recorded |

## Repository map

```text
agent/               chat agent: turn loop, tools, guardrails, memory, identity, OpenRouter client
  api.py             agent.api:app, the full application
scheduling/          CP-SAT solver, validator, replanning, plan store, .ics export
  api.py             scheduling.api:app (mounts intake)
intake/              PDF/text and .ics parsing, confirmation, SQLite memory, search
  api.py             intake.api:app (serves the built UI)
ui/                  React 19 + Vite front end (chat, review form, weekly calendar)
examples/            sample assignment PDF/text and class calendar
evaluation/intake/   79 annotated bundles, runner and committed results
evaluation/scheduling/  72-scenario planning evaluation: runner, cases, oracle, results
evaluation/agent/    adversarial evaluation: runner, guardrail ablation, results, real-model runs
evaluation/smoke/    live-model smoke check
evaluation/transcripts/  live-model conversation transcripts and how to record them
scripts/             compare_results.py (evaluation drift check), aggregate_runs.py (mean and range of repeated runs), record_transcript.py
docs/                design document, proposal, handoffs
requirements.lock    exact Python versions used by CI (generated)
requirements-dev.txt development tools plus the three runtime requirement files
```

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

### Checks

CI (`.github/workflows/ci.yml`) runs on every push to `main` and every pull
request. It runs these jobs:

- lint and strict type checking;
- tests on Python 3.11 to 3.14;
- the three evaluations, compared against the committed results;
- the UI's lint, tests and build;
- end-to-end browser tests of the three demo scenarios (Playwright).

Run the same checks locally before pushing:

```sh
uv venv && source .venv/bin/activate      # or: python -m venv .venv
uv pip install -r requirements.lock       # or: python -m pip install -r requirements.lock
npm ci --prefix ui                 # UI packages (also used by the UI pre-commit hooks)
pre-commit install                        # every linter below runs on each commit
pre-commit run --all-files                # run them all now (CI does this)

ruff check . && ruff format --check .     # Python lint and format
mypy                                      # strict type checking
pytest --cov                              # tests, fails below 96% coverage

# Evaluations: rerun each and diff against the committed results, as CI does
python -m evaluation.intake.run > /tmp/intake.json
python -m scripts.compare_results evaluation/intake/results.json /tmp/intake.json
python -m evaluation.scheduling --output /tmp/scheduling.json
python -m scripts.compare_results evaluation/scheduling/results.json /tmp/scheduling.json
python -m evaluation.agent --output /tmp/agent.json
python -m scripts.compare_results evaluation/agent/results.json /tmp/agent.json

cd ui
npm run lint && npm run format:check      # ESLint (incl. JSX accessibility) and Prettier
npm test && npm run build                 # Vitest and the production build
npx playwright install chromium           # once: the browser for the end-to-end tests
npm run test:e2e                          # the three demo scenarios in a real browser
cd ..                                     # back to the repository root
```

### Linters

The pre-commit hooks (`.pre-commit-config.yaml`) are the linters. CI runs them in the "Lint & type-check (Python)" job; the UI job runs ESLint and Prettier itself.

| Linter | Checks | Settings |
| --- | --- | --- |
| [ruff](https://docs.astral.sh/ruff/) | Python lint (38 rule families, including security, docstrings, annotations and pytest style) and formatting | `pyproject.toml` |
| [gitleaks](https://github.com/gitleaks/gitleaks) | Secrets (API keys, tokens) in staged and tracked files; history scanned in CI | `.gitleaks.toml` (only if needed) |
| [mypy](https://mypy.readthedocs.io/) `--strict` | Python types (run separately, not a hook) | `pyproject.toml` |
| [ESLint](https://eslint.org/) + [jsx-a11y-x](https://github.com/es-tooling/eslint-plugin-jsx-a11y-x) | UI JavaScript, React Hooks and strict JSX accessibility rules | `ui/eslint.config.js` |
| [Prettier](https://prettier.io/) | UI formatting | `ui/.prettierrc.json` |
| [markdownlint-cli2](https://github.com/DavidAnson/markdownlint-cli2) | Markdown style | `.markdownlint-cli2.yaml` |
| `scripts/check_markdown_links.py` | Relative links and `#anchors` in Markdown resolve (offline) | none |
| [typos](https://github.com/crate-ci/typos) | Spelling in code, docs and config | `_typos.toml` |
| [yamllint](https://yamllint.readthedocs.io/) | YAML structure: duplicate keys, indentation, spacing | `.yamllint.yaml` |
| [actionlint](https://github.com/rhysd/actionlint) | GitHub Actions workflow correctness | none |
| [zizmor](https://docs.zizmor.sh/) | Security of workflows and Dependabot config | none |
| [shellcheck](https://www.shellcheck.net/) | Shell scripts | none |
| `scripts/check_required_checks.py` | Required checks in `.github/rulesets/` match workflow job names | none |
| [pre-commit-hooks](https://github.com/pre-commit/pre-commit-hooks) | Whitespace, line endings, merge markers, large files, private keys, YAML/TOML/JSON syntax | none |

Fix findings at their cause; the repository does not use `# noqa`, `type: ignore` or `eslint-disable`.

### Regenerating the lock

After changing any `requirements*.txt` range, regenerate the lock. CI
re-resolves the ranges and fails when the pinned versions differ: a range that
excludes a locked version, or a package added or removed.

```sh
uv pip compile requirements-dev.txt -o requirements.lock --python-version 3.11 --universal --generate-hashes
```

`.github/workflows/audit.yml` audits the pinned lock, the Python runtime
requirements and all npm packages weekly. Dependabot opens grouped update PRs
every Monday. It updates only the ranged `requirements*.txt` files, so **a
Dependabot Python PR fails CI until the lock is regenerated**: check out its
branch, run the command above, and push the updated `requirements.lock` to it.
CodeRabbit reviews pull requests once its GitHub App is installed (settings in
`.coderabbit.yaml`).

### Merging and security checks

Once the repository is public and `scripts/make-public.sh` has run, changes reach `main` only through pull requests. Two rulesets in `.github/rulesets/` decide when a pull request can merge:

- `main.json` requires 11 checks to pass. Those are the CI jobs (lint and type check, tests on Python 3.11–3.14, the evaluations matching their committed results, the UI build), CodeQL analysis of Python, JavaScript and the workflows (`codeql.yml`), and dependency review (`dependency-review.yml`). Dependency review fails when a pull request adds a dependency with a known high-severity vulnerability.
- `code-scanning.json` blocks pull requests that introduce new high-severity CodeQL alerts. A passing CodeQL check only means the scan ran, so this rule is what stops a merge on its findings.

Organization admins can bypass both rules on a pull request in an emergency. Nobody can push to `main` directly. The required checks match workflow jobs by name, so rename a job only together with the ruleset; the `required-checks` pre-commit hook catches mismatches. OpenSSF Scorecard (`scorecard.yml`) grades the repository's supply-chain practices weekly. Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md).
