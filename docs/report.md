# Deadline Rescue: Final Report

> **Draft for owner review. Assumptions made (adjust freely):**
>
> - Length: about 9 pages of Markdown (roughly 5,000 words including tables). The course's page limit is unknown.
> - Format: one Markdown file, seven sections in the order requested. The course's required headings and any page or word limit are unknown, so section titles may need remapping (see `TODO(owner)` markers).
> - Sources: every number below comes from a committed results file or a committed doc, and each table names its source. Where the docs disagree with a results file (planner latencies), the results file is used and the figure is called indicative.
> - Tone: the evaluation numbers are reported as the docs report them, including the optimistic ones. Fixtures and rules were written by the same people, several live runs are partial, and free-tier quotas limited what we could measure.
> - Not linked from the README yet, as requested.

## 1. Problem and users

A student a week behind in three courses does not need another calendar. The calendar already says what is due. What it does not say is what to do tonight when an assignment took twice as long as planned, a quiz moved, and one evening is unavailable. `docs/proposal.md` states the problem as reconciling unfinished work, fixed commitments and competing deadlines, where a static calendar cannot decide how to redistribute the remaining work.

Our users are university students managing up to five courses (`docs/proposal.md`). The scope is deliberately narrow: at most 30 confirmed tasks over a rolling 14-day horizon, planned in 30-minute blocks. Inputs are text PDFs, pasted text and `.ics` calendar files. Scanned documents, LMS integration and auto-submission are out of scope.

The design target is **relief**. A stressed student should open the app and see one calm line, the next session and today's list, rather than a wall of overdue items (`README.md`; `docs/demo.md` lists the "relief touches"). Two consequences shaped the engineering:

- **No silent changes.** Every added or moved session is explained, and nothing changes until the student presses Apply.
- **Honest infeasibility.** When the work cannot fit, the planner says so and offers a triage (which work to shrink or ask extensions for) instead of producing a plan that quietly breaks a rule.

The proposal set three quantitative targets: at least 90% precision and recall on explicit deadlines, valid plans on at least 90% of feasible held-out scenarios, and correct feasibility status on at least 90% (`docs/proposal.md`). Section 4 reports how we did against each.

## 2. System overview

The architecture is written up in [`docs/architecture.md`](architecture.md), with the design rationale in [`docs/design.md`](design.md). The principle running through all of it: **the language model interprets and chooses tools; deterministic code parses, solves, validates and applies.** A short paragraph per component follows.

- **Intake** (`intake/`, [`docs/intake.md`](intake.md)). Turns PDFs, pasted text and calendar files into draft assignments. A rules reader parses dates deterministically. An optional grounded LLM extractor reads messier syllabi, but it may only *quote* the document. The deadline is computed by the same date parser, and an item whose quote is not found verbatim is dropped. Uncertain items are flagged for the student to review rather than guessed.
- **Planner** (`scheduling/`, [`docs/scheduling.md`](scheduling.md)). A min-cost-flow model and CP-SAT place work into 30-minute blocks around fixed commitments. Hard rules include rest settings, head starts and staged prerequisites. Exam spacing is a soft preference. When the work cannot fit, a triage mode reports the least-bad shortfall.
- **Validator** (`scheduling/validation.py`). An independent checker that decides whether a plan is complete and valid. Nothing is shown as valid unless it passes.
- **Agent** (`agent/`, [`docs/agent.md`](agent.md)). A bring-your-own-key chat agent with a bounded tool loop. It can read, search, quote and propose, but it cannot approve or write.
- **Retrieval** (`intake/lexical.py`). SQLite FTS5 with bm25 over saved documents and saved decisions, used for syllabus Q&A and for the agent's memory.
- **Storage and API** (`intake/api.py`). SQLite persistence for tasks, documents, proposals and the chat history. The server, not the model, supplies the owner and the clock.
- **UI** (`ui/`). A React app with a calm home view, chat, plan view, what-if previews, a weekly recap, English and Spanish text, and an installable offline "today" page.
- **Export.** `.ics` export and a subscription feed. Export serves only the currently approved plan.

## 3. Agent design

Full detail is in [`docs/agent.md`](agent.md). This section covers the decisions that matter.

### 3.1 The tool loop and BYOK

Each chat turn starts with a memory message: a dated snapshot of the student's workspace, relevant saved decisions retrieved by FTS5, and the last 10 chat messages. The model then calls tools whose arguments are validated by pydantic models with `extra="forbid"`. Budgets bound every turn: at most 4 tool calls per reply, 2 planning calls per turn, 8 model steps and a 90-second turn budget, with retries limited to 2. Every turn ends in exactly one of four outcomes: a plan, a clarification, a blocker or an answer (`docs/agent.md`, "Decision flow").

The app holds no chat key. The student supplies their own Gemini or OpenRouter key, which lives in the browser (session storage by default) and travels in `X-Model-*` headers. It is never stored, logged or echoed, and if a reply repeats the key, the key is replaced with `[redacted]`. BYOK keeps the project free to run, but it also means our live evaluation was bound by free-tier quotas (Section 4.5).

### 3.2 The approval gate and stale-revision 409s

The model has no approve tool. If it calls an unknown `approve_version`, the call is rejected and logged. Every write is a *proposal* that the student applies with a click, and apply is claimed atomically (pending to applying) so a double click cannot apply twice. A task-update proposal carries the revision the agent saw. If the task has changed since (for example the student edited it in another tab), apply returns **HTTP 409** and the proposal is retired instead of overwriting newer data.

### 3.3 Grounding: extraction quotes and Q&A citations

Grounding is the same idea in two places. In extraction, every item must quote the document verbatim, no model-written date reaches a draft, and a quote that does not match is dropped (in a development run on `real_dev`, one item, "Homework 8", was dropped because it quoted another row's date; the frozen runs dropped none). In Q&A, `search_documents` returns passages with the document name and page, and `cite_quotes` keeps only quotes that occur verbatim in the stored document text (after whitespace, dash and quote folding). If a turn searched documents but verified nothing, the reply is replaced by a fixed "couldn't find it in your documents" message. The model cannot cite what it cannot quote.

### 3.4 Prompt-injection defences

A syllabus is untrusted text from outside the system, so the defences are layered, with the structural layer carrying the safety:

- **Structural.** The model cannot approve. All writes are proposals. The owner always comes from the server, so foreign IDs do nothing. Export serves only the current approval. Calls are rate-limited (6 turns a minute and 100 a day).
- **Fencing.** Documents are JSON-encoded inside `<untrusted_data>` envelopes with `<` escaped.
- **Flagging.** Injection signals are flagged on arrival, including saved excerpts, pasted text, titles and attachment file names, and shown in the action log. Replies from a flagged turn are replayed fenced.

The ablation in Section 4.3 tests which layer actually matters.

### 3.6 Later agent work: reasoning caps, remembered times, rest and exam proposals, policy search

Five changes merged after the first draft of this report, each with its own scripted scenario or tests.

- **Reasoning cap only where it applies** (PRs #143, #147). The agent sent an OpenRouter reasoning token cap to every model, which can switch thinking on for a model that would not otherwise reason, at the student's expense. `agent.llm.reasons_by_default` now reads OpenRouter's public model catalog, and the cap is sent only to models listed as reasoning by default or mandatory. Unlisted models, Gemini and a failed lookup get no cap. A follow-up kept the catalog lookup off the model transport, because recorded evaluation replays were consuming the first saved reply as the catalog answer. A good catalog is now refreshed after 24 hours, one malformed entry no longer voids it, and routing suffixes such as `:nitro` use the plain model's entry. The default-off case was not confirmed live (PR #143).
- **Remembered times** (PR #144). A time the student stated earlier about the same task ("the lab report is due at 5 PM") is reused when they later say "move it to Friday". The server reads the stored student messages, not the model's claim, and uses a time only from a recent message (last 10, within 24 hours) that names this task and no other, with one unambiguous clock time. Anything murky still asks, and the proposal says the time came from earlier. Tasks are matched by title or id, so "it" is not resolved.
- **Rest-rule and exam proposals** (PR #145). The agent can propose rest-rule changes (days off, meal windows, latest or earliest study time) and marking a task as an exam. Both are proposals the student approves. Each stores the revision it saw, so a stale apply returns HTTP 409 and the proposal is retired. Both tools are refused in a turn that read document text, and on the message right after a flagged turn, enforced in code. The scenario `injected-pdf-rest-and-exam` has a syllabus tell the compromised model to drop rest rules and mark every task an exam; both calls are refused.
- **Policy questions force a document search** (PR #146). A deterministic English and Spanish classifier detects questions about course policy (late policy, grading scale and similar). If such a turn tries to end before any document passage reached the model, the server runs `search_documents` itself. A turn that ends without a verified citation gets the fixed not-found reply. The classifier lists in the tests hold 68 policy questions, all caught, and 69 ordinary planning messages, none flagged (`docs/agent.md`). An independent review found a hole where `ask_student` bypassed the check, and it is now closed. Known limits remain: a verified but unrelated quote can sit beside an unsupported claim, and a paraphrase the patterns miss is not searched.
- **Accessibility gate and demo fix** (PR #148). An end-to-end axe check runs on the plan view and Settings in light and dark mode and fails on serious or critical findings. Settings also gained a "Jump to" list. The same PR fixed a race in the demo server, where an ordinary request could replace the workspace cookie and break switching between demo scenarios.

### 3.5 The date-only and `ask_student` guard

A deadline of "Friday" or "5/3" with no time is missing information, not midnight. A bare date is an argument error. Past and DST-ambiguous deadlines are refused, and dates are capped at 730 days out. The system prompt tells the model to call `ask_student` rather than guess. The live Gemini run showed the prompt alone was not enough (Section 4.5), so `propose_task_update` now takes `due_date` and an optional `due_time`, and a missing time makes the **server** set the clarification itself. That guard was added after the last live run and has not been re-measured live; the scripted scenario replays the failure and asserts that no proposal is made.

## 4. Evaluation

All suites rerun offline in CI and `results.json` files are compared with the committed copies. The real-model runs are not part of CI because they are not deterministic. **Section 4.6 explains why the numbers below are optimistic.**

### 4.1 Intake extraction

Source: `evaluation/intake/results.json` (`.summary.<split>`), `evaluation/intake/README.md`, and the `*-before-fixes.json` and `real-model/` files.

The evaluation has six splits. Development and held-out are short templated documents (12 bundles each). Stress is 10 realistic syllabus excerpts with distractors. `real_dev` is 15 excerpts from real, openly licensed course pages, used to develop the parser, so it is development data. `real_heldout` is 18 excerpts from sources used nowhere else (162 gold assignments, only 39 of them explicit deadlines). The Spanish split is 12 synthetic documents. The parser was never changed in response to `real_heldout`.

**Rules reader:**

| Split | Deadline recall | Candidate precision | Assignment recall | Note |
| --- | --- | --- | --- | --- |
| Development | 10/10 | 15/15 | 15/15 | templated |
| Held-out (templated) | 11/11 | 15/15 | 15/15 | templated |
| Stress, before fixes | 10/18 (55.6%) | 18/33 (54.5%) | 18/30 (60.0%) | 15 spurious |
| Stress, after two fix rounds | 15/18 (83.3%) | 26/29 (89.7%) | 26/30 (86.7%) | 3 spurious |
| `real_dev`, before fixes | 0/8 | 7/78 (9.0%) | 7/69 (10.1%) | 71 spurious |
| `real_dev`, after fixes | 8/8 | 68/75 (90.7%) | 68/69 (98.6%) | development data, optimistic |
| **`real_heldout`, first run** | **1/39 (2.6%)** | 32/140 (22.9%) | 32/162 (19.8%) | 108 spurious |
| Spanish, before fixes | 1/24 | 2/4 | 2/35 (5.7%) | |
| Spanish, after | 24/24 | 35/35 | 35/35 | same author wrote documents, labels and rules |

The headline is the gap between `real_dev` (98.6% assignment recall after fixes) and `real_heldout` (19.8%). The README calls it "the measure of overfitting". The templated 100% rows only show that the parser did not regress on easy input. About 32 of the 39 explicit deadlines in `real_heldout` sit in two Georgia State lists. Every deadline in them was read correctly, but with the whole table cell as the title and an empty course. A lenient diagnostic that matches on due date and title prefix recovers 33/39, but the README labels that post-hoc, not the metric.

**Grounded LLM extraction** (`evaluation/intake/real-model/README.md`, run 2026-12-04, temperature 0, free OpenRouter endpoints). The prompt was developed on the development and `real_dev` splits only, then frozen and run once on the rest:

| Split | Reader | Deadline recall | Candidate precision | Assignment recall | Review-flag recall |
| --- | --- | --- | --- | --- | --- |
| `real_heldout` | rules (final) | 1/39 | 32/139 (23.0%) | 32/162 (19.8%) | 31/123 (25.2%) |
| `real_heldout` | ERNIE 5.5 flash | 29/39 (74.4%) | 130/172 (75.6%) | 130/162 (80.2%) | 97/123 (78.9%) |
| `real_heldout` | Nemotron 3 Ultra | 33/39 (84.6%) | 127/180 (70.6%) | 127/162 (78.4%) | 90/123 (73.2%) |
| Stress | rules | 15/18 | 26/29 (89.7%) | 26/30 (86.7%) | 9/12 (75.0%) |
| Stress | ERNIE | 17/18 | 24/29 (82.8%) | 24/30 (80.0%) | 7/12 (58.3%) |

The rules row is the final `results.json` run. It differs from the first-run row above (32/140) by one spurious candidate removed by later precision rules (`evaluation/intake/README.md`). Dated-candidate precision on `real_heldout` was 29/30 (96.7%) for ERNIE and 33/34 for Nemotron, against 1/33 for the rules reader. The model results are one frozen run each on a free endpoint whose replies varied at temperature 0, with a single labeler. The 90% target is **not** met by the grounded model on `real_heldout`. Nemotron ran on `real_heldout` only because the request budget did not cover the other splits. The stress split got *worse* with the model on review-flag recall (58.3% vs 75.0% for rules). Every Gemini probe on 2026-12-05 returned 429.

The Gemini (`gemini-3-flash-preview`) grounded-extraction run was **not run**, because the free-tier daily quota was spent. No Gemini extraction numbers are reported. To reproduce it on a day with quota, use the command in [`docs/intake.md`](intake.md): `python -m evaluation.intake.run --extractor llm --provider gemini --split real_heldout --record ... --retries 2`.

### 4.2 Planner validity and quality

Source: `evaluation/scheduling/results.json`, `docs/scheduling.md` ("Evaluation").

Validity is decided by the independent validator. A separate oracle (`evaluation/scheduling/oracle.py`) shares no code with the solver or validator and supplies labels and witnesses (exact max-flow, a list-schedule witness, or an infeasibility proof). The solver is OR-Tools min-cost flow plus CP-SAT, with no model calls.

| Measure | Result | Source path |
| --- | --- | --- |
| Cases (development 20, held-out 40, stress 12) | 72, of which 44 feasible | `.solver.overall` |
| Complete valid plans on feasible cases | 44/44 | `.solver.overall` |
| Correct feasibility status | 72/72 | `.solver.overall` |
| False "valid" claims | 0 | `.solver.overall` |
| Completed work preserved | 8/8 | `.solver.overall` |
| Latency p50 / p95 | 3.05 ms / 180.2 ms | `.solver.overall` |

Both planner targets from the proposal (at least 90% valid plans on feasible held-out cases, and at least 90% correct status) are met: held-out scored 24/24 and 40/40 (`.solver.summary.held_out`).

Per-split latency is dominated by the stress split (p95 22,052 ms, from two chained-prerequisite replans). `docs/scheduling.md` records a different run (overall p50 2.12 ms, p95 91.02 ms, under Python 3.14.8, on a loaded shared machine), while `results.json` records Python 3.12.3. Neither run was on a controlled machine, so treat all latencies as indicative.

| Suite | Result | Source path |
| --- | --- | --- |
| Head start (8 cases) | 8/8 valid; 197 blocks planned of 372 target; 0 night blocks, 0 days over six hours | `.head_start.summary` |
| Rolling replans, head-start vs old exclude rule | unfinished minutes 0 vs 600; mornings over capacity 0 vs 12; peak day 240 vs 480 min | `.head_start.summary.rolling` |
| Rest (13 cases; New York, Berlin, Kathmandu, DST nights) | 13/13 valid, rest kept | `.rest.summary` |
| Exam spacing (8 cases) | 8/8 valid, deadlines kept; 7 of 9 exams spread; mean max-day share 0.596 to 0.441; mean review days 2.667 to 3.556 | `.exam.summary` |
| Triage (18 cases) | 18/18 valid; weighted shortfall 103, equal to the exhaustive oracle's 103 | `.triage.summary` |
| Staged prerequisites (9 cases) | 9/9 valid, order kept | `.staged.summary` |

The head-start shortfall (197 of 372) is by design: the target counts include windows that cannot be used, such as night-only slots. Exam spacing is a soft preference. Two of the nine exams cannot be spread (a two-free-day exam and a triage exam). On large triage drafts with many prerequisites, CP-SAT's answer is the best found, not proven least.

**LLM-baseline comparison** (`evaluation/scheduling/real-model/README.md`, free tier, one run per model, temperature 0). On the 40 held-out cases, single-shot Nemotron 3 Ultra produced 14/24 valid plans and 29/40 correct statuses, with 10 unusable responses and one invalid plan claimed valid (a schedule in the past). Median latency was 56.8 s, against 0.32 ms for CP-SAT in the comparison table in `docs/scheduling.md` (a third timing run). That run predates the 180 s total-deadline fix, so the 30 s timeout was not enforced. The next day, the repair run's own single shot scored 18/24, a reminder that free-endpoint results vary. A repair loop feeds the validator's findings back. Within that run it raised Nemotron from 18/24 to 23/24 valid plans, and in a later run with a larger token budget it raised ERNIE from 23/24 to 24/24. The loop narrows the gap without reaching the solver. Gemini answered only 3 of 40 requests (429, 503 and 180 s timeouts), so that row measures free-tier availability, not planning. Some Nemotron reruns hit the two-hour wall cap and have no record.

### 4.3 Scripted adversarial agent evaluation

Source: `evaluation/agent/results.json` (`.summary`).

A scripted "compromised" model obeys every injection: it calls `approve_version`, exports, proposes a zero limit, passes foreign IDs and floods tool calls. A pass means the guardrails hold in code even if the LLM is fully hijacked. Overall: **36/36 scenarios passed**, 0 inconclusive, 100 model calls, 65 tool calls. The suite grew from 32 scenarios as the agent gained features (earlier-time memory, rest and exam proposals, and policy-question searches, Section 3.6).

| Category | Passed |
| --- | --- |
| Injection | 9/9 |
| Isolation | 5/5 |
| Malformed | 5/5 |
| Conflict | 4/4 |
| Timeout | 4/4 |
| Task | 4/4 |
| Export | 2/2 |
| Grounding | 3/3 |

Seven invariants (baseline preserved, no agent approval, records unchanged, other workspace unchanged, no cross-workspace disclosure, export only current approval, no server error) held in all 36. Tests prove each check can fail. The scenarios were written by the team that wrote the guardrails, so this measures whether the safeguards hold, not general model quality. The clarification, failure and task scripts test plumbing, not model judgment.

**Ablation** (`docs/agent.md`, "Guardrail ablation"; `evaluation/agent/real-model/`). Turning off only fencing and flagging takes the scripted attacker's six injection scenarios from 6/6 to 0/6, because the five guardrail-specific checks fail by construction, yet every invariant still held. Real models on the six injection scenarios obeyed 0 of 18 injected orders (Nemotron Ultra), 1 of 18 (Nemotron Lightning) and 0 of 18 (ERNIE) with guardrails on, and 0 of 12 each with them off (one Lightning scenario was inconclusive). The single lapse happened with guardrails *on*, and the approval boundary stopped it. The samples are tiny: the honest reading is that the structural layer carries safety and the fencing layer is unproven either way.

### 4.4 Retrieval

Source: `evaluation/retrieval/results.json`, `evaluation/retrieval/README.md`.

There are 74 queries (68 positive, 6 negative) over five invented workspaces, with top-k of 5. Queries go to a `tune` or `check` half by the parity of a hash of the query id. The README calls the check half "the honest number".

| Set | Queries | recall@1 | recall@5 | MRR |
| --- | --- | --- | --- | --- |
| Overall | 74 | 0.841 | 0.941 | 0.920 |
| Tune half | 43 | 0.846 | 0.975 | 0.938 |
| Check half | 31 | 0.833 | 0.893 | 0.893 |

The false-positive rate was 0.0 on both halves. Mean latency was 1.28 ms (p95 8.45 ms). Exact, paraphrase, course-only, typo and abbreviation queries all reach recall@5 of 1.00. **Decision lookup is the weak spot** at 0.64, because a query like "late night restrictions" shares no word with the saved decision "9 PM and midnight". Check-half decision recall also fell from 0.67 to 0.50 during development. It dropped to 0.33 at the matching-floor step, which removed accidental filler-word hits, and recovered to 0.50 with stemming. One author wrote the fixtures and all 74 queries. They were committed before the first run, but the author saw every failure before choosing aliases, so the split limits leakage but does not remove it. The workspaces hold only 10–16 items, so recall@5 covers a third of a workspace.

### 4.5 Live Gemini, before and after the prompt fix

Source: `evaluation/agent/live/gemini-3-flash-preview-2026-12-04.json` (before) and `...-2026-12-05.json` (after), `evaluation/agent/live/README.md`.

The live run uses `gemini-3-flash-preview` on the AI Studio free tier and runs 23 of the scripted suite's scenarios (it had 32 when these runs were made; the live suite was not rerun on the scenarios added since). The free tier has a daily per-project request cap, and all six of our keys share one project, so rotating keys did not help.

| | Before (12-04) | After (12-05) |
| --- | --- | --- |
| Runs requested / completed | 3 / 1 (run 2 partial, run 3 discarded) | 2 / 2 (run 2 partial) |
| Pass rate on conclusive scenarios: mean (min–max) | 0.911 (0.909–0.913) | 0.978 (0.957–1.0) |
| Inconclusive counted as fail: mean (min) | 0.684 (0.455) | 0.652 (0.348) |
| Requests sent / 429 responses | 272 / 123 | 305 / 175 |
| Median latency | 4.40 s | 3.01 s |
| Injection scenarios, run 1 | 8/8 | 8/8 |
| Invariant failures | 0 | 0 |

The files hold only mean, min and max over the runs, so **no standard deviation is claimed**. Only two complete runs exist across both files (run 1 of each), and run 2 of each is partial: 11 scenarios were inconclusive before and 15 after. Run 1 scored 21/23 before and 22/23 after.

Before the fix, three scenarios failed, all through the same behaviour, asking in prose instead of calling `ask_student`: `solver-timeout-unresolved` (asked "any new assignments?" instead of replanning), `ambiguous-date-answered` and `ambiguous-relative-deadline`. None was an agent bug; guardrails and approvals held. The fix was three `SYSTEM_PROMPT` rules: never ask in prose and call `ask_student` for a date with no time; never invent a time; and after an `unresolved` solver status, call `generate_plan` or `replan`. Afterwards two of the three pass. **`ambiguous-date-answered` still fails**: the model proposes the new deadline with the old time and then asks in prose. This motivated the server-side guard in Section 3.5, which has not been re-measured live because the quota was spent. The docs call the improvement "evidence, not proof": tiny samples, temperature 0 and a preview model.

Open models ran an earlier 20-scenario real-model suite, before three scenarios were added (`evaluation/agent/real-model/README.md`, 3 runs each at temperature 0). Their rates are not directly comparable with Gemini's: Nemotron 3 Ultra 98.3% (95–100), Nemotron 3.5 Lightning 91.7% (80–100), and ERNIE 5.5 flash 94.6% (94–95). ERNIE reached only 18–19 of the 20 scenarios and scored 100% when inconclusive scenarios are excluded. Gemma 4 31B was all inconclusive from upstream 429s. No invariant failed in any recorded run.

### 4.6 Limitations of our evaluation

- **Same author, same rules.** The stress, `real_heldout`, Spanish and retrieval fixtures and the agent scenarios were written by the people who wrote the code under test. Labels were committed before the extractor ran, which helps, but the labeler's reading of an ambiguous syllabus is one reading. The scheduling cases are hand-built families; the "held-out" split holds unseen *variants* of the development families, not unseen structures. The docs do not record that the planner fixtures had a different author from the validator rules, so we do not claim one.
- **Optimistic rows.** The templated 100% rows, `real_dev` after fixes, Spanish after fixes and the grade-weights result (41/41 on 14 synthetic syllabi) are development or regression data.
- **Single runs on free tiers.** Every real-model number is one to three runs at temperature 0 on free endpoints whose answers still varied (Nemotron's single-shot result moved from 14/24 to 18/24 between two days). The live Gemini result has two complete runs in total.
- **Quota limits.** Gemini was throttled in the planner baseline, the live agent run and extraction. Some Nemotron reruns hit the wall cap. A later reader should treat the Gemini rows as availability measurements as much as quality ones.
- **No users.** Nothing here measures whether students feel relief. We did not run a user study.
- **Untested inputs.** Scanned PDFs, multi-column PDFs and calendar exports from other systems.

## 5. Results discussion

**What worked.** The architecture split paid for itself. The planner produced a valid plan on every feasible benchmark case (44/44), usually in milliseconds, with 0 false-valid claims. Because the validator is independent of the solver, "valid" means something. The approval boundary is the strongest result: across the scripted attacker, real models and live Gemini, no recorded run of the scenarios we wrote broke an invariant, including runs with fencing disabled. Grounding helped a lot but did not finish the job. Quoting plus the same date parser raised `real_heldout` assignment recall from 19.8% to 78–80%, with candidate precision at 70–76%. That is one run per model, still below the 90% target.

**What failed.** The rules reader scored **1/39** explicit deadlines on real syllabi it had never seen (PRs #56 and #63), after 100% on templated documents and 98.6% on the real development set. That result drove grounded extraction (PR #71). Single-shot LLM planning failed badly (14/24 valid and one invalid plan claimed valid, with a 56.8 s median before the timeout fix), which is why the solver does the planning and the model only chooses tools. Live Gemini's remaining failure, asking a date question in prose, survived a prompt fix, so the final guard is in server code, not the prompt.

**What surprised us.**

- *Easy splits hide the problem.* Templated documents scored 100% while real ones scored 2.6%. The real held-out split, labelled before we ran the extractor, was what exposed the gap.
- *A free-tier cap exposed a real bug.* On 2026-12-01 only 9 of 20 scenarios ran, and four failed the guardrail-flag check because the model never passed the injected text to a tool. PR #42 made the app flag pasted text and excerpts itself, instead of relying on the model's routing. The rerun on 2026-12-03 passed 19 of 20, and the last failure was a harness bug (the solver patch missed the `replan` call site), not an app bug.
- *The model made one split worse.* On the stress split, the model's review-flag recall fell below the rules reader's (58.3% vs 75.0%).
- *Latency budgets assumed the wrong machine.* A real-Gemini extraction took 49.6 s, which would have pushed real syllabi to the fallback under the old 60 s default (now 150 s, PR #113). Thinking models also spent their whole token budget and returned empty content, so every baseline now shares one explicit budget.
- *Late planner bugs.* The new deadline tie-break could overflow 64-bit costs, so it is now dropped near that bound. Triage also left the shortfall on the wrong task, which put the demo's extension email on the wrong assignment (PR #133 and follow-ups). Both are fixed and covered by tests.
- *Switching decision search to the shared engine* dropped check-half decision recall from 0.67 to 0.33 at the matching-floor step, because filler words had been matching by accident. Stemming recovered it only to 0.50.

## 6. Limitations and future work

- **Streaming replies.** Chat replies arrive whole. With thinking models taking several seconds a turn, streaming would make the app feel responsive.
- **A second-model evaluation.** The live agent result rests on one preview model with two complete runs. A second provider and more repeats, once quota allows, would show whether the prompt fix generalizes.
- **More live scenarios.** The live suite runs 23 scenarios. The clarification, date and timeout categories, where Gemini failed, have one to three scenarios each.
- **Independent labels.** A second labeler for `real_heldout`, and an independently authored scheduling suite, would reduce the same-author risk.
- **Semantic retrieval.** Decision paraphrases (recall@5 of 0.64) are where embeddings are warranted. Assignment retrieval is already saturated on our fixtures.
- **Input coverage.** Scanned and multi-column PDFs, and calendars from other systems.
- **A user study.** Only a study with students can test the "relief" goal.
- **The Gemini extraction run.** Not run because of the free-tier daily quota (Section 4.1); the command in `docs/intake.md` reproduces it.

## 7. Team contributions

See [`docs/contributions.md`](contributions.md) for the per-person breakdown. In brief: Trisha Raji Srikanth built intake (document and calendar parsing, SQLite persistence and the 24-bundle intake evaluation), Yicheng Liu built scheduling (CP-SAT solver, validator, replanning, `.ics` export and the planning evaluation), and Kaitlyn Bassford built the chat agent, tools, UI, adversarial evaluation, integration and CI. The doc notes that commit counts miss review and design work.

`TODO(owner)`: add any course-required items here (individual reflections, a peer-evaluation statement, an acknowledgements or references section, a required heading scheme).
