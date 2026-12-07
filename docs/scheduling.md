# P2 scheduling handoff

## How the planner works

`ScheduleRequest` defines 14 local calendar days starting at `start_date` in an IANA time zone. The solver places 30-minute study blocks using UTC instants. Local day boundaries determine the daily budgets, including on daylight-saving transitions. Completed sessions and `logged_work` (minutes logged on a local day without exact times) use part of that day's budget. Each task's remaining estimate rounds up to whole blocks and already reflects any recorded progress.

The model has a Boolean for each eligible task and block. It assigns exactly the required number of blocks to each task and at most one task to each block. Every block must start at or after the server clock, fit in any study windows, avoid busy times, and end by the confirmed due time. Every unfinished prerequisite must finish before dependent work starts. An independent validator checks the resulting schedule against these rules and checks task references, duplicate blocks, and block alignment before the app saves or displays it. Calendar export validates the stored schedule again.

The objective is lexicographic. Replanning first maximizes the number of prior future blocks that keep the same task and UTC start. Below that, every solve (including a first draft) minimizes a soft quality cost: blocks in local night hours (23:00 to 07:00) cost the most; then the daily load is levelled; then earlier days are preferred. The load cost is convex: past four, six and eight hours on one local day, each further block costs more than waiting the whole fortnight, and each tier adds that cost again. So a light workload stays within four hours a day when its deadlines allow (28 hours over a fortnight becomes seven four-hour days, not one sixteen-hour day), and a crunch fills six-hour days before eight-hour ones. Any daytime block, even on the heaviest day, still costs less than one night block. The quality cost never makes a valid schedule invalid or vice versa; it only chooses among valid schedules. Replans report moved, added, and removed future sessions. The planner honours `completed_sessions` when a request carries them (the evaluation does), but the product always sends it empty: finished work reaches the planner as logged minutes that reduce each task's remaining estimate, not as session records.

**Triage when it can't fit.** When the student asks to "make the best plan anyway" (`triage=True`), each task may get fewer blocks than it needs, never more, and a new leading objective term minimizes the importance-weighted number of unplanned blocks: the task's priority (low, normal or high, the intake `priority` field) weighs 1, 3 or 9 per block. Shortfall comes first, then retention, then quality. Among equally important tasks the shortfall falls on the one due last (each deadline rank adds one `unit` to a task's bypass cost, more than any retention or quality difference but less than one importance step), so earlier deadlines stay whole and the task the "ask for more time" picker starts on does not depend on how the plan was laid out. Every hard rule still holds (busy time, study hours, deadlines, the daily limit), and a dependent may not start before any planned block of its prerequisite ends; when a prerequisite is cut short or skipped, the dependent can still be planned after whatever of it is planned. In the flow each task gets a bypass arc to the sink whose unit cost is its shortfall weight (larger than any retention or quality difference), so it stays exact without prerequisites and a lower bound with them; prerequisite horizons are not tightened, because a dependent may be cut short. In CP-SAT each task's block count is bounded above instead of fixed. The same time limits, hints and validated-hint fallback apply. A triage result that leaves work out has status `triage` and lists each task's `shortfalls` (`task_id`, `importance`, `remaining_minutes`, `planned_minutes`, `missing_blocks`); work that fits still comes back as an ordinary complete plan, so a triage plan is never presented as covering everything. The validator's `partial` mode checks triage plans: every hard rule, plus at most each task's remaining blocks.

**Staged work.** Intake links (stages of an assignment, see [intake](intake.md#staged-subtasks)) reach the solver as `prerequisite_ids` through `scheduling.intake_adapter.linked_tasks`. Links to work due before the window are dropped, and finished tasks drop out of the links (their dependents come after their prerequisites instead, as after "Clear finished"). Unfinished work due in the window, and every step before it, keeps its links, so it must all fit in order. Work due after the window moves one stage at a time: a later task whose earlier steps are all finished loses its links and gets a head start (below), and a later task with an unfinished earlier step *waits*: it is left out of this plan (`IntakeScheduleRequest.waiting`) until that step is done. Replans use the links saved now, not the baseline's. Explanations name the order ("In order: Outline, then Draft, then Research paper. Each starts once the one before is planned to finish.") and the waiting steps.

**Head starts for work due later.** A task due after the window's end (with no prerequisite links) is no longer left out until it enters the window. `ScheduleRequest.head_start_targets()` gives it a fair-share target: its remaining blocks times the window's share of the time from now until its deadline, rounded up (a 40-hour thesis due in 28 days gets 20 hours now; a far-off task gets at least one block). The target is soft. The task may get any number of blocks up to it, never more, and each block it misses costs `_HEAD_START_COST` at the quality level: below retention and every triage shortfall, so it never displaces deadline work or changes feasibility, and above any daytime block on a day of at most six hours, so a head start fills free daytime but never goes at night or makes a day longer than six hours. Priority only breaks ties between head starts (high 674, normal 668, low 666; the two lower costs skip a day already past four hours only in the window's last few hours), and a small earlier-day cost on head-start blocks puts work due in the window first wherever blocks are interchangeable. The flow gives these tasks the triage bypass arc in every mode, CP-SAT bounds them from above, the contiguity post-pass orders them last within a day, replans do not retain earlier head-start blocks (retention outweighs all quality, so keeping one could push new deadline work into the night) but use them to break ties: when a replan has earlier head-start blocks it can keep, every quality cost is multiplied by one more than the number it can keep and each one kept takes 1 off, so the bonus is smaller than any quality difference and only picks among equally good plans (two head starts that tie on cost keep their blocks instead of swapping them, and a no-change replan reports no moves), and the validator accepts any count up to the target (`head_start_progress` reports how much is covered; head starts never appear in `shortfalls`). Without such tasks every weight, plan and result is exactly as before.

**Exam prep with spaced review.** A task's `kind` is `assignment` (default) or `exam` (exams and quizzes). Intake suggests `exam` in review when a title names one ("Midterm", "Final exam", "Quiz 3", "Test 2", "Prelim"; `intake.kinds`), but only the student's click changes the draft, and the task list has an "Exam or quiz" toggle (`PATCH /api/intake/tasks/{id}` with `{"kind": ...}`, revision-checked like priority, 409 when stale; a re-save without `kind` keeps it). The planner spreads an exam's review over several days before it (`scheduling.spacing`): of the local days with free daytime before the exam it picks review days evenly from the first to the last (at least three, one more per two hours of review beyond that, never more than blocks or free days), aims for an even share on each, and wants no day above 40% of the review and a light last day of about a sixth. All of it is soft: each local day's count of an exam's blocks has a convex cost (48 per block above the even share, 96 per block on a non-review day, 192 per block past the 40% share or the light cap), in the solver's waiting units. An exam block's own slot cost leaves out the wait before its local day starts, so only its time of day is left and the pattern, not "as early as possible", picks its days; within one day it costs exactly what any block costs, so the contiguity pass (which keeps each task's blocks per day) never merges spaced review into one day. A block's time of day plus spacing stays under 312 < `_WAIT_SPAN`, so spacing ranks with waiting. One exchange of blocks through several tasks can add such gains up (each exam it passes adds its own change and breaks the telescoping of other tasks' waiting once), so with exams the waiting span grows by `2 * _WAIT_SPAN` per exam and every tier above it (load, head start, night, rest) is derived from the grown span exactly as without exams (`_Tiers`): spacing never buys a heavier day, a missed head-start block, a night block or rest time. Like waiting, it may move other work later within its deadline. Spacing never changes which plans are valid, sits below retention and every triage shortfall (`max_quality` covers it), and never makes the validator reject a plan; `exam_spacing` reports each exam's days, largest daily share and whether it is spread, as advice. The flow gives each exam one node per local day whose parallel arcs carry that day's convex cost; CP-SAT gets an overload variable per step. A head-start exam (due after the window) spreads its target the same way without a light day and plans as many blocks as before; prerequisites stay hard. Explanations say "Midterm review is spread over Mon, Thu, and Sun, a little each day, which helps it stick.", or calmly why not: "Only 2 days were free before Midterm, so review is split across those." Marking a task as an exam joins the input fingerprint only when a workspace has exams, so older fingerprints stay valid. Without exams every weight, plan and result is exactly as before.

Three techniques keep realistic workloads (30 tasks over all 672 open blocks) fast:

- **Min-cost flow.** Without prerequisites the whole model is a min-cost flow (source → task → block → local day → sink, with one day → sink arc per load tier at rising cost, which makes the convex load cost exact). OR-Tools' flow solver proves infeasibility when the maximum flow cannot carry every block, and otherwise returns an optimal schedule directly. With prerequisites the flow on tightened deadlines (each prerequisite must leave room for its dependents) is a relaxation: it still proves infeasibility and gives a lower bound. A flow solve that OR-Tools does not report as optimal proves nothing, so CP-SAT decides instead.
- **Prefix chains.** Prerequisites are encoded as monotone Boolean chains (`active[i]` = "the prerequisite still has a block at slot *i* or later"); a dependent block at slot *i* forbids `active[i]`.
- **Hints.** CP-SAT starts from a complete hint: the flow schedule relabelled so prerequisites come first, the previous plan repaired around new conflicts, or an earliest-deadline-first assignment. When the hint already meets the flow bound no search runs. Otherwise CP-SAT (presolve off, eight workers under a wall-clock limit, one worker under a deterministic limit) runs. A replan stops as soon as a solution's retention is certified against the flow bound or its own bound. A first draft (nothing to retain) first finds any plan if its hint is incomplete, then gets an improvement phase of at most one second (one deterministic unit under a deterministic limit) that stops early only at a proven quality optimum. If CP-SAT runs out of time while a complete hint that passes validation is in hand, that hint is returned as `feasible` (with solver status `UNKNOWN`) rather than reporting `unresolved`.

**Contiguous sessions.** The objective only sees which blocks are used, how many each task gets and which previous blocks are kept, not which task fills an unkept block, so the flow and CP-SAT can interleave tasks every half hour. Before validation a post-pass regroups each local day's unkept blocks into one run per task, in earliest-deadline order among tasks whose same-day prerequisites have had their run. Kept blocks and blocks across local midnight stay put, every task keeps its blocks per day (so daily limits, study hours and triage shortfalls are unchanged), and a day whose regrouping would break a deadline or prerequisite keeps its blocks. The regrouped plan is validated independently; if it fails, the plan as solved is checked instead. On a four-task, 28-block New York request this cuts 22 sessions to 13; on the stress split 383 to 370 and on the triage split 48 to 44 (the development and held-out plans were already one session per task and day). Evaluation statuses and validity are unchanged.

**Rest protection.** The student can protect rest in Settings → Rest: days off (any weekdays, at least one left open), up to three meal times (local `[start, end)` windows on the hour or half hour, within one day, not overlapping), and an optional latest (`no_study_after`) and earliest (`no_study_before`) study time. `ScheduleRequest.rest` holds them as `RestRules`, and they are hard rules like busy time: `free_block_starts()` drops every block that touches rest time, so the flow, the hints, the repair and CP-SAT cannot use it, and the validator reports a `rest` violation for any planned session that does. Rules read the local wall clock in the plan's time zone, moment by moment, so they are DST-safe: a 1-2 AM rule covers both 1 AM hours on a fall-back night and nothing on a spring-forward night, a day off covers the whole 23- or 25-hour local day, and zones with 30- or 45-minute offsets work the same way. The solver decides a block that starts on a local half hour with one UTC offset throughout by its first minute and walks every whole minute otherwise; the validator always walks every minute of every session, and the evaluation oracle has its own minute-by-minute check. Completed sessions and logged work are history and are never judged by rest rules. Triage plans keep rest too, so a shortfall caused by rest shows up as a shortfall, and its explanation says rest is why. Head starts only use time outside rest. Because rest blocks are never free, the contiguity pass cannot fill them, and a run broken by a meal stays two sessions. When rest is why the work doesn't fit, the student can tap "allow this once" (`allow_rest_once` on a preview or replan): that one request treats rest blocks as free again but adds `_REST_COST` (twice the night cost) to each, more than any other block can cost, so the plan uses rest time only where nothing else is left (head starts and greedy hints treat those blocks like night, and a replan does not retain a previous block that sits in rest time, since retention outweighs that cost). The saved rules are unchanged and apply to the next plan; the request records the choice, so the validator, approval and calendar export accept that plan. Rest rules live in the same JSON constraints record as the other limits, so rows saved before them read as "no rest" without a migration, and empty rules leave the input fingerprint unchanged, as study hours did when they were added. The chat assistant can read the rules and propose changes to them, which the student applies like any other change (see [Rest rules and exams](agent.md#rest-rules-and-exams)).

| Result | Meaning |
| --- | --- |
| `feasible` | A complete schedule passed independent validation. This includes every first draft (there is no retention score to certify). |
| `optimal` | A complete schedule passed validation and the flow or CP-SAT proved the best attainable retention score. Quality is the best found, not necessarily proven optimal. |
| `triage` | Only when triage was requested: a valid partial schedule that leaves the listed `shortfalls` unplanned, with the least importance-weighted shortfall found (proved least when CP-SAT or the flow settles it; every evaluation case reaches the exhaustive optimum). It is not itself a proof that the work cannot fit, which is why the UI offers triage only after an `infeasible` result. |
| `infeasible` | The flow bound or CP-SAT proved that the constraints admit no complete schedule. |
| `unresolved` | Search ended without proving infeasibility or returning a usable schedule. |
| `solver_error` / `invalid_plan` | CP-SAT reported an unexpected status or the result failed independent validation. |

The Python API rejects malformed requests with `ValueError`. On the combined server, malformed preview settings return HTTP 422, including names `zoneinfo` loads that are not IANA zones (`localtime`, `Factory`, `posixrules`). Replanning can return HTTP 409 when revised inputs conflict with the stored request's constraints.

```mermaid
flowchart LR
    Intake[Confirmed assignments and busy intervals] --> Request[Scheduling request]
    Request --> Solver[CP-SAT solver]
    Previous[Previous plan] -->|Replan| Solver
    Solver --> Validator[Independent validator]
    Validator -->|Complete, or labelled triage, valid schedule| Draft[New draft and any changes]
    Draft --> View[Weekly calendar]
    View -->|Explicit approval| Approved[Approved version]
    Approved -->|Current inputs and revalidation| ICS[Calendar download]
```

## Integration contract

The callable planner takes confirmed inputs and leaves storage to the application. The default five-second limit is a wall-clock cap that starts when the solve does, so building the flow, the hints and the CP-SAT model counts against it; requests the flow settles finish without CP-SAT and are not cut short by it. `deterministic_time_limit` additionally caps CP-SAT's deterministic work units (with one worker) so results near the limit reproduce across machines; the evaluation uses it. See the [typed request and session models](../scheduling/models.py).

```python
def solve_schedule(
    request: ScheduleRequest,
    *,
    time_limit_seconds: float = 5.0,
    preferred_sessions: Sequence[Session] = (),
    deterministic_time_limit: float | None = None,
    triage: bool = False,
) -> SolveResult: ...  # .status, .sessions, .violations, .shortfalls


def validate_schedule(
    request: ScheduleRequest, sessions: Sequence[Session], *, partial: bool = False
) -> tuple[Violation, ...]: ...


def task_shortfalls(
    request: ScheduleRequest, sessions: Sequence[Session]
) -> tuple[TaskShortfall, ...]: ...


def replan_schedule(
    request: ScheduleRequest,
    *,
    previous_sessions: Sequence[Session] = (),
    time_limit_seconds: float = 5.0,
    deterministic_time_limit: float | None = None,
    triage: bool = False,
) -> ReplanResult: ...


# scheduling.api: the exact request a replan of version_id solves (used by
# the replan route and by the agent's infeasibility explanation).
def replan_request(
    owner: str, version_id: str, body: PreviewRequest, now: datetime, store: PlanStore
) -> ReplanInputs: ...  # .previous, .adapted (IntakeScheduleRequest), .solved


def export_plan_ics(
    plan: StoredPlanVersion, *, owner: str, version_id: str
) -> bytes: ...
```

The combined app at `scheduling.api:app` mounts the existing intake application and serves the built React UI. It loads reviewed task IDs, due dates, estimates, and busy intervals through `intake.api.planning_inputs(owner)`. The adapter includes tasks due within the selected 14 days, gives tasks due after them a head start, and returns `excluded_task_ids` only for tasks due before the window. The server clock determines which blocks remain schedulable within that window. Both planning routes accept `{"start_date": "2026-11-25", "timezone": "America/New_York"}` in the JSON body, plus an optional `"triage": true` to make the best plan anyway when the work cannot all fit. A triage draft is stored with a `triage` flag (older snapshots decode as complete plans) and is approved, restored and exported like any draft, always revalidated as a partial plan; `.ics` summaries are unchanged. `PATCH /api/intake/tasks/{task_id}` with `{"priority": "low" | "normal" | "high"}` changes a confirmed task's priority, and `{"kind": "assignment" | "exam"}` its kind (both accept the `revision` the student saw and answer 409 when it is stale); priority was already part of the input fingerprint, and exams join it only when there are some, so existing fingerprints stay valid and an edit makes earlier drafts stale.

| HTTP route under `/api/scheduling` | Response or action |
| --- | --- |
| `POST /preview` | Returns `start_date`, `timezone`, `result`, `excluded_task_ids`, `version_id`, `changes`, `history_entry`, `explanation`, `at_risk` (task ids an infeasible request would leave short, largest shortfall then earliest deadline; empty otherwise) and `rest_conflict` (true only when allowing rest time once would help: an infeasible request that would have a complete plan with rest allowed, by the exact capacity count, confirmed by a short solve when prerequisite links make the count only a bound, or a triage plan with a short deadline that rest time adds room to). Creates a draft ID when a validated schedule has study blocks. The body is `{start_date, timezone}` plus optional `triage` and `allow_rest_once` (this plan alone may use rest time where nothing else is left); the replan route takes the same body. |
| `POST /versions/{version_id}/replan` | Loads the owned baseline and current confirmed inputs. A successful replan returns a new draft version and `changes.moved`, `changes.added`, and `changes.removed`, including when zero study sessions remain. |
| `POST /what-if` | Side-effect-free preview of one proposed change; see [What-if preview](#what-if-preview). Body `{start_date, timezone}` plus exactly one of `tasks`, `edits`, `limits` or `rest`. Returns `status`, `summary`, `has_baseline`, `start_date`, `timezone`, `sessions`, `shortfalls`, `changes`, `explanation` and `excluded_task_ids`. Saves nothing. |
| `POST /versions/{version_id}/approve` | Records approval of the exact stored draft. Returns `version_id` and the server's `approved_at` timestamp. Approving an earlier approved version whose inputs are still current makes it the latest approval again (rollback) and keeps its original timestamp. Approving the latest approval again changes nothing. |
| `GET /versions/latest-approved` | Returns `{ "plan": null }` or the workspace's latest (in approval order, not timestamp order) independently validated approval with `version_id`, `approved_at`, `start_date`, `timezone`, `sessions`, `titles`, and `inputs_changed`, plus `shortfalls` and `explanation` for a triage plan. If an old approval fails revalidation the route still answers 200 with `valid: false`, `inputs_changed: true` and an `invalid_reason`, so restoring never fails; the UI shows "This approved plan no longer fits; replan". The browser uses it to restore the calendar and planning settings on refresh. |
| `POST /versions/{version_id}/checkins` | Needs the CSRF header. Records how a session went (`done`, `partly` with `minutes`, or `missed`) from 15 minutes before it starts (409 earlier; the focus timer can start that early, and its "I'm done" can come before the planned end), once per session of an approved version, and logs the work. Optional `actual_minutes` (1 to 1440, not with `missed`) is the focus timer's real minutes: stored with the first answer and used by [pace learning](#pace-learning), never logged as work. The work is stamped from the session's start and split at local midnight (in the plan's time zone) so each local day is charged its own share of the minutes. A `done` check-in adds its minutes back when the input fingerprint is computed, so doing the plan as approved keeps `inputs_changed` false; `partly` and `missed` make it true. Returns a receipt with `actual_minutes`, `already_recorded` and `superseded`. |
| `GET /pace` | Read-only. Returns `{ready, finished_tasks, needed, ratio, message, suggestions}`. Each suggestion has `task_id`, `from_minutes`, `to_minutes`, `percent`, `basis` (`course` or `all`) and a calm `message`. Reading also records the first estimate of any task not seen yet (saving through this app already does). |
| `POST /pace/apply` | Needs the CSRF header. Body `{tasks: [{task_id, from_minutes, to_minutes, revision}]}`; each suggestion from `GET /pace` carries the task `revision`. Re-confirms each task through intake's `/confirm` (so its checks apply) with that revision, then returns `{applied: [ids]}`. If any task was edited, deleted or given a different suggestion since the student looked, nothing is written and the answer is 409 ("This task changed since you looked. Here's the updated suggestion."); the UI refreshes and re-offers. The UI replans afterwards, so the solver and validator check the result. |
| `GET /recap?week=YYYY-MM-DD&tz=Area/City` | Read-only. The [weekly recap](#weekly-recap) of the Monday-to-Sunday week containing `week` (default: the current local week) in the student's zone `tz` (default: the approved plan's, else UTC; 422 for an unknown zone). Returns `{week_start, week_end, timezone, quiet, minutes_studied, days_studied, longest_streak, sessions: {planned, done, partly, missed}, tasks_finished, deadlines_met, comparison, message, details, note, suggestion}`. |
| `GET /versions/{version_id}/calendar.ics` | Returns `text/calendar` for the latest approved, independently validated version with study sessions in the current workspace while its input fingerprint matches. |
| `GET /reminders` | Returns `{ "minutes": 10, "revision": 0 }`: minutes before a session the calendar reminds the student (0 is Off; default 10, revision 0 until saved). |
| `PUT /reminders` | Body `{ "minutes": 0 \| 5 \| 10 \| 15 \| 30, "revision"?: int }`. 422 for any other value; 409 when `revision` is given and another tab saved since. Returns the saved `{minutes, revision}`. |
| `GET /feed` | Returns `{ "active": false }` or `{ "active": true, "created_at": ... }`. It never returns the link. |
| `POST /feed` | Needs the CSRF header. Creates the calendar-subscription link, or replaces the existing one, which revokes it. Returns 201 `{ "url": "/api/scheduling/feed/<token>.ics", "created_at": ... }`. This is the only time the token is shown. |
| `DELETE /feed` | Needs the CSRF header. Revokes the link. Returns 204, also when there was none. |
| `GET /feed/<token>.ics` | Public: no cookie or sign-in. Returns the owner's latest approved plan as `text/calendar`; see [Calendar subscription feed](#calendar-subscription-feed). Unknown, malformed and revoked tokens answer a plain 404. |
| `GET /constraints` | Returns the workspace's declared `daily_max_minutes` (null when unrestricted), `blocked` periods, `study_start`/`study_end` (null when every hour is available), `rest` (`{days_off: ["sunday", ...], meals: [{start, end}], no_study_after, no_study_before}`, local `"HH:MM"` times or null; all off by default) and the `revision` they were saved at (0 until the first save). |
| `PUT /constraints` | Replaces them. `daily_max_minutes` is a multiple of 30 from 0 to 1440. `blocked` holds up to 50 timezone-aware `{start, end, label}` periods of at most 14 days. `study_start` and `study_end` are local `"HH:MM"` times without an offset, both or neither, on the hour or half hour, and different; an end at or before the start wraps past midnight. A body without `rest` keeps the saved rest rules. With `revision`, a save made after another tab saved answers 409. Malformed bodies return HTTP 422. |
| `PUT /constraints/rest` | Replaces only the rest rules, read and written with the other limits in one transaction, and returns the whole record with its new revision (shared with `/constraints`, 409 when the given `revision` is stale). Days off are weekday names (at least one day stays open), meals at most three non-overlapping same-day windows, and the earliest time must come before the latest; all on the hour or half hour. Malformed bodies return HTTP 422. |

`explanation` (on preview and replan responses) is deterministic text from [`scheduling/explain.py`](../scheduling/explain.py), or null:

| Outcome | `explanation` |
| --- | --- |
| `infeasible` | The first deadline whose work exceeds the free study time before it, with minutes needed and available, or a note that only the combination of ordering, limits and busy time fails. When rest rules are what keep the time short (the work would have a complete plan with rest allowed once), it says so, names them, says how much rest time the first short deadline needs, and offers "just this once" or the Rest settings; the response's `rest_conflict` is then true so the UI shows that one-tap choice. When rest is only part of the shortage it says how much time the rules keep free and offers nothing it can't deliver. |
| Any planned outcome with rest rules | First, one line: "Your rest is protected: Sundays off, 12:00-1:00 PM kept free for meals, and no study after 10:00 PM.", or for an allowed-once plan how much rest time it used and where ("Just this once, this plan uses 2 hours of your rest time (Sunday, your day off)."). A replan move caused by a rest rule names it: "Essay: Sunday is your day off, so this moved from ... to ...". |
| `feasible` / `optimal` replan with changes | One line per moved, added or removed future session (back-to-back 30-minute blocks of one task are grouped, e.g. "Lab Report 4: moved from Wed, Nov 25, 2:00-4:00 PM to ..."), joined with `\n` (moves say whether the old time now overlaps busy or blocked time or falls outside the study hours). |
| `feasible` / `optimal` first draft or unchanged replan | null, unless the plan has head starts |
| Any planned outcome with work due after the window | One line per head start from `explain_head_starts`, before any change lines (after the triage summary): "A head start on Thesis, due Mon Jan 04: 20 h of its 40 h in these two weeks, its fair share of the time until then.", or, when short or empty, that the free daytime left ran out, since head starts come after work due sooner and keep days to six hours. |
| `triage` | A calm summary from `explain_triage`: what still fits ("Everything important fits." only when the cut work is all below the priorities present), each task cut short ("Reading 9 gets 1 h of its 2 h") or skipped, the first over-capacity deadline as the reason (or the combination of rules; "once your rest is kept" when rest rules cost that deadline time), and a reminder that priorities can be changed (and, when rest is part of the reason, that rest time can be used just this once, with `rest_conflict` true). Replan change lines follow. |
| `unresolved` | "The solver ran out of time before finding a schedule. This does not prove that the work cannot fit; nothing was changed." |
| `solver_error` / `invalid_plan` | The matching status text; nothing was changed. |

Declared constraints apply to every new draft and replan in the workspace. Blocked periods become busy intervals and study hours become study windows on every local day, so the solver and the independent validator both enforce them. Once a workspace has saved constraints, its current declared limit and study hours (or none, after clearing) replace any carried from a replan baseline. Work logged in intake counts against the daily limit of the local day (in the plan's time zone) on which it was logged, because intake records when progress was logged, not when the work happened. Each PUT replaces the whole set, so two tabs editing at once keep the last write. Each draft records the fingerprint of the inputs and limits it was solved with, so editing either while the solver runs leaves that draft stale. Non-empty constraints are part of the input fingerprint (study hours only when set, so earlier fingerprints stay valid), so editing them makes earlier drafts and approvals ineligible until the student replans and approves again. The server derives `owner` from the intake workspace cookie. The scheduling sidecar selected by `DEADLINE_PLAN_DB` stores plan snapshots, approval timestamps and an approval sequence (added in place to older databases, tracked with `PRAGMA user_version`). It keeps the 50 newest unapproved drafts per workspace and never prunes approved versions; deleting the workspace (`DELETE /api/intake/workspace`, which this app overrides) removes all of its versions, approvals, constraints and calendar feed link before the intake records. A snapshot that no longer decodes (for example, one saved with a time zone that is no longer supported) is logged and skipped in history and approval recovery; requests that name it answer HTTP 410 instead of failing. Unknown versions, including pruned drafts, answer HTTP 404 with a message saying only the newest drafts are kept. Replanning writes a new draft while preserving the old snapshot. Blocks that have already started at replan time, including one in progress, are history: they are neither kept nor reported as removed, and their work still counts as remaining until the student logs progress. Each draft requires its own approval. A changed input fingerprint makes old versions ineligible for approval or download. After a refresh, an approval with changed inputs is available as a replan baseline and marked accordingly. An approved empty version has no downloadable calendar events. Calendar events use UTC timestamps and stable IDs derived from workspace, task, and session start. A continuous run of 30-minute blocks of one task is one event, matching the sessions the UI and check-ins show. Calendars that subscribed before this change see their old per-block events replaced by the merged ones on their next refresh. Prerequisites are API and evaluation only for now: the product's intake and planning flow never sets them, though the solver and validator enforce them when a request does. Event summaries use confirmed titles. Source document content stays in intake.

## What-if preview

`POST /api/scheduling/what-if` answers "how would my plan change if I saved this?" without saving it. The body is the planning window (`start_date`, `timezone`) and exactly one proposed change (anything else is 422):

| Field | Proposed change | Checked as |
| --- | --- | --- |
| `tasks` | New or revised assignments, in `/confirm`'s shape (1 to 30) | `/confirm`: the same write, with every one of its rules |
| `edits` | A new `minutes` estimate and/or local `due` for saved assignments, each with the `revision` the student saw | `/confirm` again, rebuilt from the saved row like pace apply; an unknown id is 404 |
| `limits` | Study limits, in `PUT /constraints`'s shape (a body without `rest` keeps the saved rest rules) | `PUT /constraints` (`limits_after`) |
| `rest` | Rest rules, in `PUT /constraints/rest`'s shape | `PUT /constraints/rest` (`rest_after`) |

**No writes.** A task change runs the real save (`intake.api.write_tasks`: revision check, estimate not below logged work, stage deadlines, zone and deadline rules, task limits) inside `trial_database()`, a transaction that is always rolled back, and reads the resulting inputs through it. No task, revision number, document, limit, plan version or pace row is stored; the tests compare a full `iterdump()` of both databases before and after every kind of change, including refused ones. Limit changes are computed in memory by the save's own helpers. A stale `revision` is 409, exactly as when saving, and so is saving what was previewed after something else changed it, so the page's usual calm re-offer appears.

**The would-be plan** is solved as a replan of the latest approved plan (`replan_from`, the same function the replan route uses, given the proposed inputs and limits), so unchanged sessions stay where they are and `changes` (`moved`, `added`, `removed`) is the diff against the approved plan, as for a replan. Without an approved plan there is nothing to compare: `has_baseline` is false, `changes` is null and the plan is a fresh solve. The solve is complete-or-nothing first; only when that is `infeasible` is the best-plan-anyway (triage) solve also run, so a plan that fits costs one solve and a plan that doesn't costs two, each under the solver's usual time budget (no extra time is granted).

`status`:

| Status | Meaning | `summary` ends |
| --- | --- | --- |
| `fits` | A complete plan exists | "Everything is still on time." ("Everything would fit." when the approved plan already left work out, or there is none) |
| `triage` | It would not all fit; `sessions` is the best plan the student would get by planning anyway and `shortfalls` lists what it leaves out | "Something would have to give: Quiz would be skipped and Essay would get 1 hour of its 3 hours." |
| `infeasible` | The solver proved it cannot all fit and the best plan could not be worked out in time (`changes` is null) | "...there wasn't time to work out the best plan. Nothing has been changed." |
| `unresolved` | The solver could not tell in time, or failed | "...so I can't say. Nothing has been changed." |

`summary` is deterministic text from [`scheduling/whatif.py`](../scheduling/whatif.py): the diff as one sentence ("This would add 2 sessions on Thu and move Lab 4 from Fri 3 PM to Sat 10 AM."; back-to-back blocks count as one session, two moves are named and the rest counted, and "This would not change your plan." when nothing moves) followed by how it ends. `explanation` is the longer text a replan gives (every moved, added or removed session, rest kept, why work is left out).

**Cost.** There was no solver rate limit to inherit, so the endpoint has its own: one preview at a time per workspace and `WHAT_IF_MAX_ACTIVE` (4) across the server, otherwise 429 with `Retry-After: 3`. The slot is held until the response, including its explanation (which can run a short solve), is built, and is released in a `finally`, so a failed solve never holds it. The counters are per process: with several server workers each admits its own previews. A task preview also takes SQLite's writer lock briefly (the trial write, before the solve), as any save does.

`excluded_task_ids` lists unfinished assignments due before the planning window starts; they are not in the plan, so the summary names them ("Lab 4 is due before your planning window starts, so it is not in this plan.") instead of calling everything on time. A move to the same weekday of another week names the dates ("from Fri, Nov 27, 3 PM to Fri, Dec 4, 3 PM"). `edits` takes up to 200 assignments (the same as a pace apply); `tasks` up to 30.

In the UI, **Preview how this changes my week** sits beside the real save for new assignments (Check details), pace suggestions, study limits and rest rules. **Save this change** runs that form's own save (sending the revision it loaded) and then replans through the normal path when there is a plan; **Never mind** discards the preview, which also disappears if the inputs are edited after it.

## Calendar reminders

Each event in the download and the feed contains one `VALARM` (`ACTION:DISPLAY`, `TRIGGER:-PT<n>M`, `DESCRIPTION:Study session for <title> starts in <n> minutes`), so the student's calendar app does the reminding. `<n>` is the workspace's reminder setting: Off (no alarm), 5, 10 (default), 15 or 30. The setting lives in its own `workspace_reminders` table (owner, minutes, revision) behind `GET/PUT /reminders`, with the same revision and 409 pattern as constraints. It is deliberately not a planning constraint: it is outside the input fingerprint, so changing it never makes an approved plan stale. The feed and the download read it on every request, so a change reaches subscribers on their next refresh (the body and its ETag change). Event UIDs do not depend on the setting, so calendars update events in place. The alarm text reuses the event's sanitized title (or "Your study session starts in n minutes" when untitled), so it shows nothing the event does not already show. Folding and escaping come from the `icalendar` writer, tested with long Spanish titles. Code: `scheduling/reminders.py`, `_alarm` in `scheduling/export.py`, and Settings → Reminders in `ui/src/CalendarReminders.jsx`.

## Calendar subscription feed

A student subscribes once in Google, Apple or Outlook Calendar, and each newly approved plan appears in it. Code: [`scheduling/feed.py`](../scheduling/feed.py) (tokens, rate limits, log redaction), the `/feed` routes in `scheduling/api.py`, `PlanStore.set_feed` and friends in `scheduling/plan_store.py`, `export_feed_ics` in `scheduling/export.py`, and Settings → Calendar in `ui/src/CalendarFeed.jsx`.

**Link.** `POST /api/scheduling/feed` makes a token with `secrets.token_urlsafe(32)` (256 bits, 43 characters) and returns the URL once. The server stores only `SHA-256(token)` in the `calendar_feeds` table of the `DEADLINE_PLAN_DB` file (one row per owner: owner, hash, creation time), so a leaked database cannot be turned back into working links. Creating again replaces the row, which revokes the old token in the same statement. `DELETE /feed` removes the row, and `PlanStore.delete_owner` (so "Delete all my data") removes it with the rest of the workspace. The URL is relative; the page adds its own origin, and also offers a `webcal://` form for Apple Calendar and desktop Outlook.

**Reading.** `GET /api/scheduling/feed/<token>.ics` hashes the presented token, looks the hash up, confirms the stored digest with `hmac.compare_digest`, and serves that owner's latest approval (by approval order, as `latest-approved` does). Events and UIDs are the same as the one-off download, so a calendar app that was given the file keeps matching events. The feed adds `X-WR-CALNAME`, `REFRESH-INTERVAL;VALUE=DURATION:PT1H` and `X-PUBLISHED-TTL:PT1H`. Apps treat the refresh interval as a hint, and Google Calendar ignores it and polls every several hours. Nothing else is served: no draft titles, no other plan versions, no workspace identifiers.

- **Stale approvals keep being served.** If the student's inputs changed after approval (`inputs_changed`), the feed still serves the last approved plan. Only a new approval changes it. Blanking the calendar the moment a due date is edited would be surprising and would drop sessions the student may already be following; the web app shows the "needs a refresh" state, and approving a new plan updates the feed. Events that are not in the new plan disappear from subscribers' calendars when their app next refreshes.
- **Before the first approval** the feed is a valid empty calendar, so subscribing first works. A plan with no sessions is also an empty calendar.
- **A stored plan that fails validation** answers 503 with `Retry-After`, so subscribers keep what they have instead of receiving an empty calendar.
- **Caching.** `Cache-Control: private, no-cache` with a strong `ETag` (a digest of the body, which is deterministic for one approval). `If-None-Match` gets 304. `HEAD` works. Every answer carries `Referrer-Policy: no-referrer`, `X-Robots-Tag: noindex, nofollow` and `X-Content-Type-Options: nosniff`.
- **404.** Unknown, malformed (not 43 URL-safe characters) and revoked tokens all return the same plain-text `Not Found` with identical headers. Malformed tokens skip the database.
- **Rate limits** (in-process sliding windows; with several workers each keeps its own count): 30 fetches a minute per token, 60 a minute for tokens that do not exist (all callers together), 3,000 successful fetches a minute across all tokens, and 10 link creations or rotations an hour per workspace (429 on `POST /feed`). Over a limit the answer is 429 with `Retry-After`. Valid fetches never draw on the unknown-token budget, so guessing cannot starve real subscribers, and a token is charged against its own budget only once it matches a real feed, so junk tokens cannot evict its window from the bounded (4,096 entries) table. A database error answers a plain 503.
- **Logging.** The application never logs a token or owner on this route. A web server's access log does write the path, so importing `scheduling.api` installs `RedactFeedTokens` on the `uvicorn.access` and `gunicorn.access` loggers, turning the token into `[redacted]`. Other servers and any reverse proxy in front must be configured not to log the path of `/api/scheduling/feed/`.
- **Sign-in mode.** The read route does not use the identity dependency, because calendar apps cannot send the proxy header or a login session. The proxy must let `GET /api/scheduling/feed/` through unauthenticated, and everything else stays behind it. Creating and revoking a link still resolve the owner from the identity header.
- **CSRF.** `POST` and `DELETE /feed` need `X-Requested-With: deadline-rescue` outright.

The threat model is in [design.md](design.md#calendar-feed-threat-model).

## Replanning walkthrough

This walkthrough was verified in Chrome against the combined app and in its HTTP integration tests. The server clock was fixed at 09:00 on November 25, 2026, in `America/New_York`. See the [browser startup steps](../README.md#run-the-app).

| Turn | Action | Observed result |
| --- | --- | --- |
| 1 | Confirm a 90-minute lab report due at 11:30, generate a draft, approve it, and download the calendar. Reload the page. | The approval and planning window return. Both downloads contain the same two events, 09:00–10:00 and 10:30–11:00 (the first merges two back-to-back blocks). |
| 2 | Import a calendar event at 09:00–09:30, reload, and select **Replan, keeping what I can**. | The earlier approval is available as a baseline. The result is `optimal`. The conflicting block moves to 10:00. The UI highlights the move. The other blocks stay in place. |
| 3 | Try downloading the new draft before approval. | HTTP 409 requests approval. The original snapshot remains stored, and its download also returns HTTP 409 because the calendar changed. |
| 4 | Approve the new draft and select **Download calendar (.ics)**. | HTTP 200 returns one event, 09:30–11:00. Its start differs from every earlier event, so it has a new calendar ID and replaces them. |
| 5 | Move the due date before the start date and replan, approve, and reload again. | The new approved version has zero study sessions. It returns after reload and has no download action. |

## Evaluation

The [scenario definitions](../evaluation/scheduling/cases.py) hold three splits. Every case has two turns: an earlier valid plan and one change to confirmed inputs or time. Both planners receive the same revised request, including recorded completion, and the same earlier schedule, and get one attempt at the second turn.

- **Development (20) and held-out variants of the development families (40).** Ten small hand-built families (busy time, missed blocks, progress, estimates, clock changes, load, deadlines, daily limits, dependencies, competing work), six variants each. The held-out cases are unseen *variants* of the same families, not unseen structures, and they stayed out of solver tuning. Feasibility comes from a separately constructed complete schedule; infeasibility from simple capacity counts. These splits are unchanged for comparability with earlier runs.
- **Stress (12).** Genuinely different structures: full 14-day open horizons with 25-30 tasks, mixed evening deadlines with daily caps, chained prerequisites, four DST weeks (New York, Chicago, London, Sydney), history that uses today's cap, and four infeasible cases whose total work fits the fortnight but not the deadline, cap or prerequisite structure. Labels and witnesses come from an [independent oracle](../evaluation/scheduling/oracle.py) that shares no code with the solver or validator: an exact maximum flow without prerequisites, a list-schedule witness accepted by the oracle's own checker, or a tightened-flow relaxation proving infeasibility. Tests cross-check it against brute force on tiny requests and against all 60 hand labels.

- **Triage (18).** Nine overloaded families (priority against an earlier deadline, three priority levels, 45- and 50-minute rounding, a daily limit over two days, busy time, a prerequisite, a three-task chain, a dependent due before its prerequisite could finish, and completed work using the daily limit), two variants each across four time zones. Every case is proved infeasible as a complete plan by the oracle above. The label is the least importance-weighted shortfall from an exhaustive, memoized search over every slot assignment ([`triage_optimum`](../evaluation/scheduling/oracle.py)), which tests cross-check against plain enumeration. The solver passes a case when its plan is labelled `triage`, passes both the scheduling validator and the oracle's checker as a partial plan, and has exactly the oracle's weighted shortfall. It is reported in a separate `triage` block (`--split triage`), so the existing splits' results are unchanged.

- **Staged (9).** [Workspaces with stages](../evaluation/scheduling/staged.py) go through the real intake adapter: a paper due this week in four stages, stages with their own earlier deadlines under a daily limit, two staged projects around a quiz, an order that cannot fit although each task fits alone, a chapter due after the window before and after its first stage is done, an in-window milestone that holds back a later draft, a finished assignment whose long open stage still gets a head start, and later reading that must finish before quiz prep due this week. A case passes when its outcome is the expected one and agrees with the oracle's label for the required work, the plan validates with the validator and the oracle's checker (head starts capped at their targets), every linked task starts after its prerequisites' planned blocks end (checked from the sessions alone), and exactly the expected stages wait. Reported in a separate `staged` block (`--split staged`); the other blocks are unchanged.

- **Head start (8 snapshots, 3 rolling).** [Snapshot cases](../evaluation/scheduling/head_start.py) mix deadline work with work due after the window: a lone thesis, mixed horizons, five hours of daily deadline work, a full daily limit, night-only free time, three projects competing for two hours a day, an overloaded triage window and an October DST week. A case passes when the plan validates with the validator and the oracle's checker (each head start capped at a fair share recomputed independently), plans the in-window work exactly as without the paced tasks (oracle feasibility, and for triage the same weighted shortfall), and puts no head-start block at night or on a day over six hours. Rolling cases replan every morning for three to four weeks from the previous plan while the student does exactly the first day's plan, with head starts and the old way (work left out until it enters the window). Each morning's plan is also replanned once with nothing changed, and `unchanged_replan_moves` counts the blocks that replan moves; the "two-projects" case (two 40-hour projects due after the window whose head starts tie on cost) moved 77 blocks this way before head-start ties went to the previous plan, and moves none now. Reported in a separate `head_start` block (`--split head_start`), so the other splits' results are unchanged.

- **Rest (13).** [Rest cases](../evaluation/scheduling/rest.py) set rest rules in New York, Berlin and Kathmandu (UTC+5:45): a Sunday off, a whole weekend off, a lunch that splits a session, three meals, earliest and latest study times over three full days, a 1-2 AM rule on the November fall-back night (covering both 1 AM hours, with exactly enough time left), a 2-3 AM rule on Berlin's March spring-forward night (covering nothing), work that fits in three days but not with Sunday off (infeasible), its triage plan (two hours short), the same work with rest allowed once, a prerequisite chain, a head start, and a replan of an older plan into a new day off. The oracle reads the rules on its own, minute by minute. A case passes when the outcome is the expected one and agrees with the oracle (an infeasible case must also fit once its rest rules are dropped, so rest is the cause), the plan passes the validator and the oracle's checker, no planned minute is rest time (or, allowed once, exactly the two hours needed are), and the triage shortfall is exact. All 13 pass, and the allowed-once plan borrows 120 minutes of Sunday. Reported in a separate `rest` block (`--split rest`); rest rules default to off, so every other block's results are unchanged.
- **Exam (8).** [Exam cases](../evaluation/scheduling/exam.py) plan windows in New York with an exam or quiz: a lone midterm, a midterm after two deadlines, two exams around an essay, a midterm with only two free days, days off with a two-hour daily limit, a head-start final due after the window, a midterm after a staged notes step, and an overloaded triage window. Each case is also planned with its exams marked as ordinary work, as before spacing. A case passes when the plan validates (validator and oracle checker), deadline work is not harmed (same outcome, same weighted triage shortfall, no more night blocks, every in-window assignment fully planned), no minute is rest time, and exactly the expected exams are spread. All 8 pass; 7 of 9 exams are spread (the two-free-day and triage exams cannot be), the mean largest daily share falls from 0.596 to 0.441 and the mean number of review days rises from 2.67 to 3.56, with no extra night blocks. The spacing metric is advisory. Reported in a separate `exam` block (`--split exam`); every other block is unchanged apart from latency, since requests without exams build exactly the same model.

The validator determines whether a feasible plan is complete and valid. "Completed work preserved" is scored from the request's recorded history (no proposed block may overlap it), so a planner is not penalized for not echoing history; for the solver it is close to a structural guarantee. Unresolved outcomes count against feasibility accuracy. Move counts match unchanged future blocks by task ID and UTC interval, then pair each task's remaining old and new blocks chronologically. Latency measures the planning call, including the flow, CP-SAT and in-process validation. The solver ran with a deterministic CP-SAT budget of 10 units on one worker (reproducible, but slower than the API's eight workers). The p95 uses the nearest rank.

| Measure | Development | Held-out variants | Stress | Overall |
| --- | ---: | ---: | ---: | ---: |
| Complete valid plans among feasible cases | 12/12 | 24/24 | 8/8 | 44/44 |
| Correct feasibility status | 20/20 | 40/40 | 12/12 | 72/72 |
| Invalid schedules claimed valid | 0 | 0 | 0 | 0 |
| Cases preserving recorded completed work | 2/2 | 4/4 | 2/2 | 8/8 |
| Moved future blocks across valid replans | 7 | 14 | 214 | 235 |
| Median / p95 latency | 1.95 / 3.91 ms | 1.86 / 9.74 ms | 73.07 / 22672.94 ms | 2.12 / 91.02 ms |
| Planner calls / model calls | 20 / 0 | 40 / 0 | 12 / 0 | 72 / 0 |

On the head-start split all 8 snapshot plans are valid and keep the in-window work exactly; they plan 197 of 372 target blocks, with no night blocks and no head start on a day over six hours. The shortfall is by design: the full window (0 of 40), night-only time (0 of 19), triage overload (0 of 40), five-hour days (28 of 40) and two hours a day shared by three projects (56 of 120, the high-priority one first). Replanning daily, the "crunch" case (four evening hours, an 8-hour problem set each Monday due Friday, a 50-hour project due in 24 days) leaves 600 minutes unfinished (240 of a problem set and 360 of the project, because triage cuts the later deadline first among equally important work) with 12 over-capacity mornings the old way and nothing unfinished with head starts; in "exam-week" the heaviest day drops from 8 to 4 hours. Each morning keeps the previous plan's blocks where it can, as a replan does, and no morning in either run lacks a validated plan.

On the triage split the solver's plans are valid and labelled `triage` in 18/18 cases and match the oracle's optimal weighted shortfall in 18/18 (total weighted shortfall 103 for both). A separate randomized check during review (1,800 solves of 900 tiny requests with random prerequisites, limits, busy time and history, plus 400 replans) also found no mismatch. These cases are small: on large first drafts with many prerequisites, CP-SAT may spend the budget before improving on its hint, so the triage shortfall there is the best found, not proven least.

The stress p95 comes from the two chained-prerequisite replans, which CP-SAT solves (and certifies retention for) within its deterministic budget (10 units at one worker, which fixes the result; the evaluation's wall-clock guard is an hour, so a loaded machine cannot cut these searches short and change their plans); the prerequisite-free stress cases are settled by the flow in well under a second. The [case-level results](../evaluation/scheduling/results.json) were recorded with Python 3.14.8 and OR-Tools 9.15.6755 on a shared, heavily loaded development machine, so absolute latencies are indicative only. Browser, storage, and network time are outside that measurement. These are still constructed benchmarks: the stress split widens structure and scale but is not a sample of real student workloads.

Run the evaluation from the repository root after installing development dependencies.

```sh
python -m evaluation.scheduling --output evaluation/scheduling/results.json
python -m evaluation.scheduling --split stress   # one split, printed
```

The harness accepts `--baseline-model PROVIDER/MODEL` with `OPENROUTER_API_KEY` set. `--provider gemini` (with `--baseline-model gemini-3-flash-preview`) and `--api-key-env NAME` select Google AI Studio and a specific key variable; a run records `provider` and never the key. It makes one JSON-mode request per case at temperature 0, records usage and cost when the provider supplies them, and scores the output using the same rules (`--baseline-mode repair` adds validator feedback and retries; see below). The model only returns `status` and `sessions`; recorded history is read from the request. Each request has a true total deadline of 180 s (`BASELINE_TOTAL_TIMEOUT_SECONDS`), enforced by streaming the reply through `agent.llm.post_within_deadline` and recorded in the report as `total_timeout_seconds`; a request that has not finished by then is a `provider_timeout`. The httpx phase timeout (`phase_timeout_seconds`, 30 s) only catches a silent connection, because OpenRouter keeps slow connections alive with bytes while the model thinks and each byte restarts the read timer. Automated tests exercise the integration with mocked responses and a trickling reply on a fake clock. [OpenRouter chat completions API](https://openrouter.ai/docs/api/api-reference/chat/create-a-chat-completion)

Single-shot baseline on the held-out split. Recorded 2026-12-02 on `main` at `91f7fa0` with `nvidia/nemotron-3-ultra-550b-a55b:free` ([record](../evaluation/scheduling/real-model/README.md)). Caveats: one model, temperature 0, free tier, one run of the held-out split only; the development and stress splits were not run, and the file is not compared by CI. This run predates the total-deadline fix: its recorded `timeout_seconds: 30` was a per-phase limit that was not actually enforced on the whole request, which is why the median request took 56.8 s and p95 113 s. The recorded results are unchanged; a rerun would record `total_timeout_seconds: 180` and could differ.

| Held-out (40 cases, 24 feasible) | CP-SAT system | Single-shot LLM baseline |
| --- | --- | --- |
| Complete valid plans on feasible cases | 24/24 | 14/24 (58.3%) |
| Correct feasibility status | 40/40 | 29/40 (72.5%) |
| Plans presented as valid that violate hard constraints | 0 | 1 (`missed-05`, schedules in the past) |
| Responses that were not a usable plan | 0 | 10 (`invalid_response`) |
| Median / p95 latency | 0.32 / 0.91 ms | 56.8 / 113.0 s |
| Requests / cost | 0 model requests, 40 planner calls | 40 requests, 0 USD (free tier) |

The committed `results.json` still records the baseline as `not_run` because CI reruns it offline.

**Repair loop.** `--baseline-mode repair` gives the LLM a stronger chance. It sends the same single-shot request first. When a plan arrives, the independent validator's findings (or the parser's error) go back to the model verbatim, and it retries up to K=2 times (`REPAIR_RETRIES`). The final answer is scored by the same rules. The report records attempts and requests per case and scores the first attempt separately as `first_attempt`, so one run pairs single shot and repair on the same replies. A reply with no content carries no plan to give feedback on, so it is not retried, and a provider failure during a retry keeps the last plan that arrived. `--min-call-interval SECONDS` spaces requests, and a paced run waits out HTTP 429 (up to 3 retries) before it scores a case. Tests use mocked responses (`scheduling/tests/test_evaluation_repair.py`).

Recorded 2026-12-03 on the held-out split with three free models, one run each ([records and details](../evaluation/scheduling/real-model/README.md)):

| Held-out (40 cases, 24 feasible) | Complete valid plans, single to repair | Correct status, single to repair | Invalid plans claimed valid | Requests (mean attempts) |
| --- | --- | --- | --- | --- |
| CP-SAT system | 24/24 | 40/40 | 0 | 0 model requests |
| `nvidia/nemotron-3-ultra-550b-a55b:free` | 18/24 to 23/24 | 32/40 to 37/40 | 0 | 46 (1.15) |
| `baidu/ernie-5.5-flash-preview:free` | 21/24 to 22/24 | 37/40 to 38/40 | 0 | 41 (1.03) |
| `nvidia/nemotron-3.5-lightning:free` (4,096 tokens) | 0/24 to 0/24 | 0/40 to 0/40 | 0 | 40 (1.00) |

Feedback from the validator closes much of the gap for nemotron, but no model matches the solver, and the solver needs no model request. Lightning spent its whole 4,096-token budget on reasoning and returned empty content on every case (confirmed with one diagnostic request), so neither mode had a plan to score. Nemotron's single shot varies between runs: 14/24 on 2026-12-02 and 18/24 here. Median wall time per case was 50.6 s (nemotron), 11.5 s (ernie) and 28.6 s (lightning), including request pacing. Caveats: one run per model, free tier, held-out split only.

**Token budget fix (2026-12-03).** The 4,096-token rows above measured a cap: reasoning models spent the whole `max_tokens` thinking and returned empty content (`finish_reason: length`, confirmed for lightning and for nemotron-ultra). Every baseline request now sets `max_tokens` 32,768 and, on OpenRouter, `reasoning: {"max_tokens": 8192}` (`BASELINE_MAX_TOKENS`, `BASELINE_REASONING`); both are recorded in the report, and a length stop is its own `token_limit` failure. Gemini gets the same `max_tokens` and no `reasoning` field. Reruns (details in the [records](../evaluation/scheduling/real-model/README.md)):

| Held-out (40 cases, 24 feasible) | Complete valid plans, single to repair | Correct status, single to repair | Invalid plans claimed valid | Requests |
| --- | --- | --- | --- | --- |
| `nvidia/nemotron-3.5-lightning:free` | 10/24 to 14/24 (was 0 to 0) | 25/40 to 30/40 (was 0) | 6 to 0 | 47 |
| `baidu/ernie-5.5-flash-preview:free` | 23/24 to 24/24 (was 21 to 22) | 38/40 to 40/40 (was 37 to 38) | 2 to 0 | 43 |
| `gemini-3-flash-preview` (AI Studio free tier) | 0/24 to 0/24 | 3/40 to 3/40 | 0 | 40 per key |

Gemini got a reply on only 3 of 40 cases with either key (`http_429`, `http_503` and 180 s `provider_timeout` for the rest), so its row measures free-tier availability, not planning. On the stress split, nemotron-ultra went from 0/12 to 2/12 correct status with 0/8 valid plans: 8 of 12 requests now hit the 180 s total deadline instead. The nemotron-ultra held-out rerun was stopped at the wall-time cap and has no record, so its 4,096-token row stands and is probably understated.

The same model, single shot, also ran on the other splits on 2026-12-03. On development it scored 8/12 valid plans and 16/20 status, with 1 invalid plan claimed valid. On stress it scored 0/8 valid plans and 0/12 status. All 12 stress replies were `invalid_response`; a later diagnostic request confirmed the cause was the 4,096-token cap (see above).

## Verification and team integration

- Test, coverage, lint and type-check results are reported by CI on every push (see the repository's Actions tab); the coverage floor is 96%. The scale tests in `scheduling/tests/test_solver_scale.py` check that 30-task, 672-block workloads, with and without prerequisite chains and daily caps, solve well within the limit.
- **Integrated intake and scheduling:** The combined server uses intake's remaining minutes after logged work, rounds once to 30-minute blocks, and enforces saved calendar coverage. Drafts and replans automatically populate the intake history view. Intake work entries measure effort; they carry no exact session start/end, so the adapter does not invent elapsed blocks. Their logging time does count against that local day's daily limit (`ScheduleRequest.logged_work`). The scheduler retains explicit completed sessions and prerequisites already present on a baseline, and its daily cap and study windows unless the workspace has saved constraints. Its standalone form uses the solver defaults for new drafts.
- **P3** owns the chat and tool wiring. It needs to map authenticated identity to the same owner for intake, approval recovery, replanning, and export. It also needs to obtain explicit user approval for the exact version and route export through the server checks. The combined app currently exercises those paths with the existing intake workspace cookie. `agent.api:app` now maps a trusted identity header to that owner for all of these routes; see the [P3 agent handoff](agent.md#identity-and-workspaces).

## Pace learning

`scheduling/pace.py` compares what finished tasks needed with their first
estimates. Logged work is capped at the estimate, so without the focus timer
an overrun shows up only when the student raises an estimate while working,
and quicker work only when they mark a task "Done early"
(`POST /api/intake/tasks/{id}/finish`, which lowers the estimate to the
minutes logged; in "Your assignments" the button appears once some time is
logged, and not on an assignment whose steps are still open).

**Real minutes from the focus timer.** A check-in made after a timed session
also carries `actual_minutes`, the minutes the timer measured with pauses left
out. They are stored beside the check-in (`session_checkins.actual_minutes`,
plan-store schema version 5) and never logged as work: progress stays capped
at the estimate, so the solver, the validator, the input fingerprint and
intake's revision checks see exactly what they saw before. For a finished
task, `pace.real_minutes` swaps each timed session's logged (capped) minutes
for its measured ones, in both directions: a session that ran 25 minutes
over adds 25, one done in 40 of 60 planned minutes removes 20, and work
logged any other way counts as logged. A timed session counts for at most
twice its planned length (`pace.timed_minutes`), so a timer left running
overnight cannot pin the pace on its own; the focus view also asks whether the
timer kept running when it reads more than twice the plan. If the timed shares
ever exceed the task's logged total (work removed after the check-in), the
plain logged total is used. Shrinkage and clamping are unchanged. A timer
started on an earlier approval checks in on the shown approval when that keeps
the same session, so a replan never asks about it twice. The timer itself lives in the
browser (`ui/src/focusTimer.js`): a start time and paused intervals in
localStorage, one timer at a time, so a reload never loses or drifts it.

The plan store (`pace_tasks`,
added in plan-store schema version 3; the store is at version 5) therefore
remembers each task's first estimate, its final estimate and logged minutes,
and keeps that row when the task is later cleared or deleted. The first
estimate is recorded when the task is saved: this app serves
`POST /api/intake/confirm` and the finish route itself, recording what intake
holds before and after calling the same intake functions, so an edit can never
become a task's first estimate; reads of the workspace or pace record any task
saved another way. A task is a sample when its logged minutes
reached its estimate; detached work of deleted tasks never counts, and tasks
whose estimate came from a suggestion are excluded so accepting one cannot
feed back into the pace. The ratio is the mean of `actual / estimated`,
shrunk toward 1.0 by three imaginary tasks, clamped to 0.5 to 2.0, and absent
below three samples. A course gets its own ratio at three samples of its own
(shrunk toward the whole-student ratio). A suggestion scales only the minutes
still to do, rounded to 5 minutes. Nothing changes without the student's
accept, the solver is untouched, and `get_pace_summary` gives the chat agent
the same read-only report (it cannot propose or apply). A task done early is
a sample that took less than its first estimate, so pace learns in both
directions. Applying a suggestion flags the task in the plan store before
intake writes the new estimate (and unflags it if that write fails): the two
are separate databases, and a crash between them then only loses one
suggestion and one sample, instead of leaving a scaled estimate unflagged to
be offered again and counted as its own sample. Applies of one workspace run
one at a time, and a failed one unflags only tasks intake still holds at the
revision the student saw, so a losing concurrent apply never clears the
winner's flag. Recording estimates on save is best effort: a plan-store error
is logged and never fails the save.

## Weekly recap

`GET /api/scheduling/recap` (`scheduling/recap.py`, wording in
`scheduling/recap_copy.py`) looks back at one local week, read-only and scoped
to the workspace cookie. Definitions:

- **Week.** Monday to Sunday in the student's zone (`tz`, else the approved
  plan's). The bounds are two local midnights converted to UTC with
  `zoneinfo`, so a week with a daylight-saving change is 167 or 169 hours and
  nothing is dropped or counted twice. An entry's day is its local date.
- **Minutes studied.** Work entries recorded in the week, including entries
  whose task was deleted (`task` empty). A check-in from the focus timer
  swaps its logged minutes for the timer's `actual_minutes` (bounded by
  `pace.timed_minutes`) instead of adding to them, so a timed session is
  counted once. Days studied are the distinct local days with work; the streak
  is the longest run of consecutive such days in the week.
- **Sessions.** Merged blocks of the latest approved plan that started in the
  week and have ended, plus any session checked in that week (under any plan
  version; a repeat answer keeps the kindest). `done` is kept, `partly` is
  partly kept, `missed` counts for neither, and unanswered sessions are only
  planned.
- **Tasks finished** are tasks whose logged work reached the estimate and whose
  last work entry fell in the week; **deadlines met** are those due in the
  week with the last work before the due time.
- **Comparison.** Against the previous week's minutes, only when this week
  is more (over 10%) or similar (within 10%); never when it is less.
- **Suggestion.** For the current week only: the lightest planned day of next
  week when it plans at most half an average day ("Next week looks lighter on
  Tuesday.").

The copy is warm and factual ("This week you studied 9 hours across 5 days and
finished 3 assignments. That's real progress."). A week without study is "A
quiet week. Whenever you're ready, your plan is here." with no counts. Missed
sessions are never listed or counted in the text; at most one kind line says
"A couple of sessions slipped — that's normal; your plan already adjusted."

The plan view (`ui/src/WeeklyRecap.jsx`, mounted once in `ScheduleDraft.jsx`)
shows last week's card on the first visit of a new week when it has anything
to say, until dismissed (remembered per week in localStorage), and a small
"This week" link opens the current week's card at any time.
