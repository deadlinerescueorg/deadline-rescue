"""Find a feasible, sensible study schedule.

The model has one Boolean per (task, free 30-minute block) pair. Hard
constraints: each task gets exactly its required blocks before its deadline,
each block holds at most one task, prerequisite work precedes dependent work,
and each local day stays within its remaining daily budget.

The objective is lexicographic. Retaining previous future blocks (replans)
always dominates; below that a soft quality cost avoids local night hours
most, then levels the daily load, then prefers earlier days. The load cost is
convex: past four, six and eight hours on one local day each further block
costs more than any amount of waiting, so a light workload is spread out
before it is pulled earlier. The quality cost never changes which schedules
are valid, only which valid schedule is returned.

Two exact tools keep realistic workloads fast:

* A min-cost flow (source -> task -> block -> local day -> sink) solves the
  whole model exactly when there are no prerequisites: its maximum flow
  decides feasibility and its minimum cost is the optimal objective. With
  prerequisites it is still a valid relaxation (deadlines are tightened so
  that dependents keep room), so a short flow proves infeasibility.
* Otherwise CP-SAT solves the model. Prerequisites use monotone Boolean prefix
  chains, and an earliest-deadline-first assignment on the tightened deadlines
  seeds a complete solution hint. First drafts then get a short improvement
  phase, and a complete valid hint is returned if CP-SAT runs out of time.

Triage (``triage=True``) is for work that cannot all fit. Each task may get
fewer blocks than it needs, never more, and the objective puts the
importance-weighted count of unplanned blocks ahead of everything above:
shortfall, then retention, then quality. Between equally important tasks the
shortfall falls on the one due last (a tie-break worth one ``unit`` per
deadline rank, above retention and quality, below any importance weight), so
earlier deadlines stay whole and the same task is named however the plan is
laid out. Every hard rule still holds, and a
dependent's blocks follow all of its prerequisite's planned blocks.
Prerequisite horizons are not tightened, since a dependent may be cut short.
The flow gains a task -> sink bypass arc whose unit cost is the task's
shortfall weight, so it stays exact without prerequisites and a lower bound
with them; CP-SAT bounds each task's blocks from above instead of fixing
them. A triage result that leaves work unplanned has status ``TRIAGE`` and
lists each task's shortfall; one that plans everything is an ordinary
complete plan.

Head starts pace work due after the window (``ScheduleRequest.
head_start_targets``): each such task may get up to its fair-share target of
blocks, and each block it misses costs ``_HEAD_START_COST`` (less a small
importance tie-break) at the quality level, below retention and below every
triage shortfall. That cost exceeds any daytime block on a day of at most six
hours but not a night block or one past six hours, so a head start is planned
exactly where it is cheap and never makes deadline work infeasible, since
the target is never required. Its blocks also cost a little more on earlier
days (``WINDOW_DAYS - 1 - day``), so where blocks are interchangeable work
due inside the window comes first. The flow gives these tasks the same
task -> sink bypass arc as triage, CP-SAT bounds them from above, and the
validator accepts any count up to the target.

Exams and quizzes (``Task.kind``) get spaced review (``scheduling.spacing``):
before planning, each exam gets a review pattern over its free days, and
each local day's count of its blocks adds a convex spacing cost at the
quality level. An exam block's own slot cost leaves out the waiting before
its local day starts (``_Slots.day_bases``), so only its hour of the day is
left and the pattern, not "as early as possible", decides its days; within
one day it costs exactly what any task's block costs there. Its hour plus
spacing is under ``SPACING_SPAN < _WAIT_SPAN``, so spacing ranks with
waiting. One exchange of blocks through several tasks can add such gains
up: each exam it passes can gain its own hour and spacing change and break
the telescoping of other tasks' waiting once, under ``_EXAM_PAD`` in all.
So with exams the waiting tier's span grows by ``_EXAM_PAD`` per exam and
every tier above it (load, head start, night, rest) is derived from that
span exactly as without exams (``_Tiers``): spacing never buys a heavier
day, a missed head-start block, a night block or rest time. It may still
move other work later within its deadline, as waiting allows.
Spacing never changes which plans are valid and lies below retention
and every triage shortfall (``max_quality`` covers it). A head-start exam
spreads its target the same way, without a light last day; prerequisites
stay hard; and the contiguity pass keeps each task's blocks per day, so it
never merges spaced review into one day.

Rest rules (days off, meal times, earliest and latest study times) are hard:
rest time is never a free block (``ScheduleRequest.free_block_starts``), so
the flow, the hints and CP-SAT alike cannot use it, and the validator checks
it again. When the student allows rest time for one plan, those blocks come
back with ``_REST_COST`` added, more than any other block costs, so the
plan uses rest time only where nothing cheaper is left; head starts and
greedy hints treat them like night blocks.

Before release, each local day's unretained blocks are regrouped into one
run per task (``_contiguous``), at the same objective value. Regrouping only
reuses slots the plan already holds, so it never fills rest time, and a run
interrupted by a meal stays two sessions. Every returned
schedule is checked by the independent validator first; a regrouped plan
that fails is replaced by the plan as solved.
"""

from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from graphlib import TopologicalSorter
from itertools import pairwise
from math import isfinite
from time import monotonic
from zoneinfo import ZoneInfo

from ortools.graph.python import min_cost_flow
from ortools.sat.python import cp_model

from .models import (
    BLOCK,
    IMPORTANCE_WEIGHTS,
    SECOND,
    WINDOW_DAYS,
    Importance,
    ScheduleRequest,
    Session,
    Task,
    normalize_future_sessions,
)
from .spacing import OFF_PATTERN_COST, OVER_CAP_COST, SpacingPlan, plan_spacing
from .validation import (
    TaskShortfall,
    Violation,
    ViolationCode,
    task_shortfalls,
    validate_schedule,
)

DEFAULT_TIME_LIMIT_SECONDS = 5.0
# CP-SAT workers for wall-clock solves; deterministic budgets use one worker.
PARALLEL_WORKERS = 8
# Local wall-clock hours the quality objective avoids: [23:00, 07:00).
NIGHT_START_HOUR = 23
NIGHT_END_HOUR = 7
# Blocks per local day (4, 6 and 8 hours) past which each block costs more.
LOAD_TIERS = (8, 12, 16)
# CP-SAT's quality-improvement budget for a first draft that has a plan.
IMPROVE_SECONDS = 1.0
IMPROVE_DETERMINISTIC = 1.0
_BLOCK_SECONDS = int(BLOCK.total_seconds())
# The most any sum of triage costs may reach before the deadline tie-break is
# dropped: well inside the 64-bit integers CP-SAT and the flow solver use.
_COST_LIMIT = 1 << 60
# Waiting costs one unit per hour after the window start.
_HOUR = 2 * BLOCK
_WAIT_SPAN = WINDOW_DAYS * 24
# Each tier a day's load passes adds this per further block. It exceeds any
# waiting difference, so levelling the load always beats finishing earlier.
_TIER_COST = _WAIT_SPAN + 1
# Any daytime block, even late in the window on the heaviest day, costs less
# than one night block.
_NIGHT_COST = _WAIT_SPAN + len(LOAD_TIERS) * _TIER_COST + 1
# A head-start block left unplanned costs this much for a high-priority task
# and up to eight less for lower priorities, which only breaks ties between
# head starts. Waiting plus the earlier-day tie-break is at most _WAIT_SPAN
# (one hour of a fall-back DST window over _WAIT_SPAN - 1, less the day's
# tie-break), so with one load tier it stays below this: a high-priority head
# start fills daytime up to six hours a day (lower ones skip a day past four
# hours only in the window's last few hours). A block in a day's second tier
# costs 2 * _TIER_COST plus a positive wait and tie-break (the first day's
# tie-break, or later days' waiting), and a night block at least _NIGHT_COST,
# both more than any of these, so a head start never makes a day pass six
# hours and never goes at night.
_HEAD_START_COST = _WAIT_SPAN + _TIER_COST + 1
# A rest block opened by "allow this once" costs this much on top of its
# waiting and night costs. A non-rest block adds at most _WAIT_SPAN, the
# night cost and every load tier, which is 2 * _NIGHT_COST - 1, so any rest
# block costs more than any other block, and far more than a head start is
# worth: rest time goes to deadline work that has nowhere else to go.
_REST_COST = 2 * _NIGHT_COST
# With exams the waiting tier's span grows by this much per exam, and every
# tier above is derived from the grown span as above (see _Tiers). In one
# exchange of blocks through several tasks each exam can add at most its own
# hour and spacing change (under SPACING_SPAN < _WAIT_SPAN) and break the
# telescoping of other tasks' waiting once (under _WAIT_SPAN), so the grown
# span covers everything waiting and spacing can gain in any exchange.
_EXAM_PAD = 2 * _WAIT_SPAN
_FLOW_STATUS = "OPTIMAL"
# OR-Tools saturates a min-cost flow's total cost at this value on overflow.
_INT64_MAX = 2**63 - 1

Assignment = dict[str, set[int]]


class _FlowError(Exception):
    """OR-Tools did not solve the min-cost flow to optimality."""


class SolveStatus(StrEnum):
    """Outcome of a feasibility search and independent validation."""

    FEASIBLE = "feasible"
    OPTIMAL = "optimal"
    TRIAGE = "triage"
    INFEASIBLE = "infeasible"
    UNRESOLVED = "unresolved"
    SOLVER_ERROR = "solver_error"
    INVALID_PLAN = "invalid_plan"


@dataclass(frozen=True)
class SolveResult:
    """Only independently validated schedules carry work sessions.

    ``shortfalls`` is nonempty exactly when the status is ``TRIAGE``: the
    plan is valid but leaves that remaining work unplanned.
    """

    status: SolveStatus
    solver_status: str
    sessions: tuple[Session, ...] = ()
    violations: tuple[Violation, ...] = ()
    shortfalls: tuple[TaskShortfall, ...] = ()


@dataclass(frozen=True)
class _Tiers:
    """One request's quality tier costs, derived from its waiting span.

    Without exams ``span`` is ``_WAIT_SPAN`` and every cost equals the module
    constant of the same name; with exams the span grows by ``_EXAM_PAD`` per
    exam and each tier keeps exactly the same relation to it.
    """

    span: int = _WAIT_SPAN

    @property
    def tier(self) -> int:
        """Return the cost per block past each load tier (``_TIER_COST``)."""
        return self.span + 1

    @property
    def night(self) -> int:
        """Return the cost of a night block (``_NIGHT_COST``)."""
        return self.span + len(LOAD_TIERS) * self.tier + 1

    @property
    def head_start(self) -> int:
        """Return a missed high-priority head-start block (``_HEAD_START_COST``)."""
        return self.span + self.tier + 1

    @property
    def rest(self) -> int:
        """Return the extra cost of a rest block allowed once (``_REST_COST``)."""
        return 2 * self.night

    def load_cost(self, blocks: int) -> int:
        """Return the convex soft cost of placing this many blocks on one day."""
        return self.tier * sum(max(0, blocks - tier) for tier in LOAD_TIERS)


def _tiers(request: ScheduleRequest) -> _Tiers:
    """Return the request's tiers: the waiting span grows per exam with work."""
    exams = sum(1 for task in request.tasks if task.is_exam and task.required_blocks)
    return _Tiers(_WAIT_SPAN + exams * _EXAM_PAD)


@dataclass(frozen=True)
class _Slots:
    """Free block starts in chronological order and their per-slot facts.

    ``night[i]`` marks a slot to avoid: local night, or rest time the student
    allowed once. ``days[i]`` is the offset of the local day containing slot
    ``i``, or -1 when the block straddles a local midnight. ``day_caps`` holds the
    remaining whole blocks of each capped day. ``limits`` maps each task with
    work to the number of leading slots it may use: those ending by its
    deadline, tightened so every dependent task still fits afterwards (not
    tightened for triage, where a dependent may be cut short).
    ``day_bases[d]`` is the waiting cost of local day ``d``'s first instant,
    which an exam's block leaves out (see the module docstring), and
    ``tiers`` the request's tier costs.
    """

    starts: tuple[datetime, ...]
    costs: tuple[int, ...]
    night: tuple[bool, ...]
    days: tuple[int, ...]
    day_caps: Mapping[int, int]
    day_count: int
    limits: Mapping[str, int]
    day_bases: tuple[int, ...] = ()
    tiers: _Tiers = field(default_factory=_Tiers)


def is_night(start: datetime, timezone: str) -> bool:
    """Report whether a block starts in local night hours (23:00 to 07:00)."""
    hour = start.astimezone(ZoneInfo(timezone)).hour
    return hour >= NIGHT_START_HOUR or hour < NIGHT_END_HOUR


def _head_start_cost(importance: Importance, tiers: _Tiers) -> int:
    """Return the cost of leaving one head-start block of this priority unplanned.

    A high-priority head start costs ``tiers.head_start`` (``_HEAD_START_COST``
    without exams); each lower level of triage weight (9, 3, 1) costs a few
    units less, only enough to break ties.
    """
    top = max(IMPORTANCE_WEIGHTS.values())
    return tiers.head_start - (top - IMPORTANCE_WEIGHTS[importance])


def solve_schedule(
    request: ScheduleRequest,
    *,
    time_limit_seconds: float = DEFAULT_TIME_LIMIT_SECONDS,
    preferred_sessions: Sequence[Session] = (),
    deterministic_time_limit: float | None = None,
    triage: bool = False,
) -> SolveResult:
    """Find a complete plan, maximizing retained future blocks when supplied.

    With ``triage`` the plan may leave work unplanned: it minimizes the
    importance-weighted unplanned blocks first (see the module docstring),
    is never INFEASIBLE, and is TRIAGE when anything is left out. The same
    limits and the same validated-hint fallback apply; OPTIMAL then also
    certifies the least attainable shortfall.

    When the exact flow or its prerequisite-respecting relabelling already
    reaches the flow lower bound, no search is needed and the limits do not
    apply. Otherwise ``time_limit_seconds`` is a wall-clock cap that starts
    when this call does, so building the flow, hints and CP-SAT model counts
    against it. ``deterministic_time_limit`` also caps CP-SAT's deterministic
    work units so results near the limit are reproducible across machines.
    When the budget runs out, a complete hint that passes validation is
    returned as FEASIBLE (``solver_status`` stays ``UNKNOWN``); without one
    the result is unresolved. OPTIMAL certifies the best attainable retention
    score; FEASIBLE certifies the hard constraints; INFEASIBLE is a proof from
    CP-SAT or from the flow bound.
    """
    for limit in (time_limit_seconds, deterministic_time_limit):
        if limit is not None and (not isfinite(limit) or limit < 0):
            raise ValueError("The time limit must be finite and nonnegative.")

    deadline = monotonic() + time_limit_seconds
    if request.pinned_sessions and (
        conflicts := validate_schedule(
            request, request.pinned_sessions, partial=True, session_details=True
        )
    ):
        return SolveResult(SolveStatus.INFEASIBLE, "PIN_CONFLICT", violations=conflicts)
    slots = _slots(request, triage=triage)
    tasks = [task for task in request.tasks if task.required_blocks]
    objective = _Objective.build(request, slots, preferred_sessions, triage=triage)
    if not triage and any(
        task.required_blocks > slots.limits[task.id]
        for task in tasks
        if task.id not in objective.paced
    ):
        return SolveResult(SolveStatus.INFEASIBLE, "INFEASIBLE")
    hint: Assignment | None = None
    bound: int | None = None
    if -1 not in slots.days:
        try:
            relaxed = _flow_assignment(request, slots, objective)
        except _FlowError:
            # A failed flow solve proves nothing; CP-SAT decides without it.
            pass
        else:
            if relaxed is None:
                return SolveResult(SolveStatus.INFEASIBLE, "INFEASIBLE")
            hint, bound = relaxed
            if any(task.prerequisite_ids for task in tasks):
                hint = _best_hint(
                    request,
                    objective,
                    (
                        _relabel(request, slots, hint, triage=triage),
                        _repair(request, objective),
                    ),
                )
            if hint is not None and objective.value(hint) == bound:
                status = (
                    SolveStatus.OPTIMAL if objective.retaining else SolveStatus.FEASIBLE
                )
                checked = _validated(request, objective, hint, status, _FLOW_STATUS)
                if (
                    not request.pinned_sessions
                    or checked.status != SolveStatus.INVALID_PLAN
                ):
                    return checked
    if triage:
        # The relabelled flow hint can be beaten by a greedy one when
        # prerequisites bind; every triage candidate is a plan, so keep the
        # cheapest.
        greedy = _greedy_candidates(request, slots, objective)
        hint = _best_hint(request, objective, (*greedy, hint) if hint else greedy)
    budget = _Budget(deadline, deterministic_time_limit)
    result = _solve_cp_sat(
        request,
        objective,
        hint
        or _best_hint(request, objective, _greedy_candidates(request, slots, objective))
        or {},
        bound=bound,
        budget=budget,
    )
    return _attribute_pin_failure(request, result, budget, triage=triage)


def _attribute_pin_failure(
    request: ScheduleRequest, result: SolveResult, budget: "_Budget", *, triage: bool
) -> SolveResult:
    """Check whether a proven infeasible plan can fit once pins are released."""
    if (
        request.pinned_sessions
        and result.status == SolveStatus.INFEASIBLE
        and not budget.exhausted()
    ):
        unpinned = solve_schedule(
            replace(request, pinned_sessions=()),
            time_limit_seconds=budget.wall(IMPROVE_SECONDS),
            deterministic_time_limit=budget.work(IMPROVE_DETERMINISTIC),
            triage=triage,
        )
        if unpinned.status in (
            SolveStatus.FEASIBLE,
            SolveStatus.OPTIMAL,
            SolveStatus.TRIAGE,
        ):
            return replace(
                result,
                solver_status="PIN_CONFLICT",
                violations=tuple(
                    Violation(ViolationCode.PIN_PLAN, task_id)
                    for task_id in sorted(
                        {pin.task_id for pin in request.pinned_sessions}
                    )
                ),
            )
    return result


@dataclass(frozen=True)
class _Limits:
    """One search's caps (wall seconds, deterministic units) and the deadline."""

    wall: float
    work: float | None
    deadline: float


@dataclass
class _Budget:
    """What is left of the caller's wall-clock and deterministic limits."""

    deadline: float
    deterministic: float | None

    def wall(self, cap: float | None = None) -> float:
        """Return the remaining wall-clock seconds, optionally capped."""
        left = max(0.0, self.deadline - monotonic())
        return left if cap is None else min(left, cap)

    def work(self, cap: float | None = None) -> float | None:
        """Return the remaining deterministic units, optionally capped."""
        if self.deterministic is None:
            return None
        return self.deterministic if cap is None else min(self.deterministic, cap)

    def limits(
        self, wall_cap: float | None = None, work_cap: float | None = None
    ) -> _Limits:
        """Return the remaining limits, optionally capped, for one search.

        With a deterministic budget the work cap governs the phase, so the
        wall cap is not applied (the overall deadline still is): a loaded
        machine must not cut a phase short of the work it is owed.
        """
        if self.deterministic is not None:
            wall_cap = None
        return _Limits(self.wall(wall_cap), self.work(work_cap), self.deadline)

    def exhausted(self) -> bool:
        """Report whether no wall-clock time or deterministic work is left."""
        work = self.work()
        return self.wall() <= 0 or (work is not None and work <= 0)

    def spend(self, units: float) -> None:
        """Deduct deterministic work already used by an earlier search."""
        if self.deterministic is not None:
            self.deterministic = max(0.0, self.deterministic - units)


class _StopAtBound(cp_model.CpSolverSolutionCallback):
    """Stop CP-SAT once a solution is within ``slack`` of a lower bound.

    For replans the slack is ``max_quality``: any schedule retaining one more
    block scores at least ``slack + 1`` lower than the current one (see
    ``_Objective``), so a solution within the slack of a valid lower bound
    (the flow relaxation's cost or CP-SAT's own bound) has the best
    attainable retention. Quality then comes from the hint or CP-SAT's
    improvements so far. Finding any plan uses the same slack, and so does
    minimizing a triage shortfall, which outweighs retention the same way;
    improving a first draft uses zero, stopping only at a proven optimum or
    the budget.
    """

    def __init__(self, bound: int | None, slack: int) -> None:
        """Remember the relaxation bound, if any, and the allowed slack."""
        super().__init__()
        self.bound = bound
        self.slack = slack
        self.settled = False

    def on_solution_callback(self) -> None:
        """Stop the search when the solution is close enough to the bound."""
        bound = self.best_objective_bound
        if self.bound is not None:
            bound = max(bound, self.bound)
        if self.objective_value - bound <= self.slack:
            self.settled = True
            self.stop_search()


@dataclass(frozen=True)
class _Search:
    """One CP-SAT run: its status, any decoded solution and the work it used."""

    code: cp_model.CpSolverStatus
    solver_status: str
    assignment: Assignment | None
    settled: bool
    deterministic_time: float


def _search(
    request: ScheduleRequest,
    objective: "_Objective",
    hint: Assignment,
    stopper: _StopAtBound,
    limits: "_Limits",
) -> _Search:
    """Run CP-SAT once from a hint under the given limits.

    CP-SAT's clock only starts at ``solve()``, so once the model is built the
    wall cap is also cut to what is left before the overall deadline; building
    the model never pushes the call past it.

    Presolve is off: the encoding is already tight (tightened horizons and
    prefix chains), and on large models presolve alone could use the whole
    budget before the hint is even loaded. With a deterministic budget the
    search uses one worker so results are reproducible; otherwise it uses
    ``PARALLEL_WORKERS`` (including large-neighbourhood search) under the
    wall-clock cap.
    """
    encoding = _encode(request, objective.slots, objective)
    encoding.add_hint(hint)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1 if limits.work is not None else PARALLEL_WORKERS
    solver.parameters.cp_model_presolve = False
    solver.parameters.cp_model_probing_level = 0
    solver.parameters.max_time_in_seconds = min(
        limits.wall, max(0.0, limits.deadline - monotonic())
    )
    if limits.work is not None:
        solver.parameters.max_deterministic_time = limits.work
    code = solver.solve(encoding.model, stopper)
    assignment = None
    if code in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        assignment = {
            task_id: {
                index
                for index, chosen in enumerate(row)
                if solver.boolean_value(chosen)
            }
            for task_id, row in encoding.choices.items()
        }
    return _Search(
        code,
        solver.status_name(code),
        assignment,
        code == cp_model.OPTIMAL or stopper.settled,
        solver.deterministic_time if assignment is not None else 0.0,
    )


def _solve_cp_sat(
    request: ScheduleRequest,
    objective: "_Objective",
    hint: Assignment,
    *,
    bound: int | None,
    budget: _Budget,
) -> SolveResult:
    """Search with CP-SAT and map its status.

    Replans search once, stopping when retention (and, for triage, the
    shortfall) is certified optimal. A first draft without a complete hint
    first searches for any plan the same way; a triage first draft, whose
    every hint is a plan, first searches the same way for the least
    shortfall. A first draft with a plan in hand then gets an improvement
    phase of at most ``IMPROVE_SECONDS`` (``IMPROVE_DETERMINISTIC`` units
    with a deterministic budget) that stops early only at a proven optimum.
    If a search runs out of time without a solution, a complete hint that
    validates is returned instead of an unresolved result.
    """
    slack = objective.max_quality
    if not objective.retaining and (
        objective.triage or not objective.complete(request, hint)
    ):
        found = _search(
            request,
            objective,
            hint,
            _StopAtBound(bound, slack),
            budget.limits(),
        )
        budget.spend(found.deterministic_time)
        if found.assignment is None:
            return _fallback(request, objective, hint, found)
        hint = found.assignment
        if budget.exhausted() or (objective.triage and found.code == cp_model.OPTIMAL):
            # With no budget left an improvement phase could only re-encode
            # the model and report UNKNOWN, and after a proven triage optimum
            # it has nothing to improve; release this solution as found.
            return _validated(
                request, objective, hint, SolveStatus.FEASIBLE, found.solver_status
            )
    limits = budget.limits()
    if not objective.retaining:
        slack = 0
        limits = budget.limits(IMPROVE_SECONDS, IMPROVE_DETERMINISTIC)
    found = _search(request, objective, hint, _StopAtBound(bound, slack), limits)
    budget.spend(found.deterministic_time)
    if found.assignment is None:
        return _fallback(request, objective, hint, found)
    status = (
        SolveStatus.OPTIMAL
        if objective.retaining and found.settled
        else SolveStatus.FEASIBLE
    )
    return _validated(request, objective, found.assignment, status, found.solver_status)


def _fallback(
    request: ScheduleRequest,
    objective: "_Objective",
    hint: Assignment,
    found: _Search,
) -> SolveResult:
    """Return a complete hint that validates when CP-SAT ran out of time."""
    if found.code == cp_model.UNKNOWN and objective.complete(request, hint):
        fallback = _validated(
            request, objective, hint, SolveStatus.FEASIBLE, found.solver_status
        )
        if fallback.status in (SolveStatus.FEASIBLE, SolveStatus.TRIAGE):
            return fallback
    return _unsolved(found)


def _unsolved(found: _Search) -> SolveResult:
    """Map a CP-SAT run without a solution to infeasible, unresolved or error."""
    if found.code == cp_model.INFEASIBLE:
        return SolveResult(SolveStatus.INFEASIBLE, found.solver_status)
    if found.code == cp_model.UNKNOWN:
        return SolveResult(SolveStatus.UNRESOLVED, found.solver_status)
    return SolveResult(SolveStatus.SOLVER_ERROR, found.solver_status)


def _validated(
    request: ScheduleRequest,
    objective: "_Objective",
    assignment: Assignment,
    status: SolveStatus,
    solver_status: str,
) -> SolveResult:
    """Regroup a slot assignment into contiguous sessions and validate it.

    ``_contiguous`` first gives each task one run per local day where the
    rules allow, at the same objective value. If that plan fails independent
    validation, the assignment as solved is checked and released instead.
    """
    contiguous = _contiguous(request, objective, assignment)
    if contiguous != assignment:
        result = _checked(request, objective, contiguous, status, solver_status)
        if result.status is not SolveStatus.INVALID_PLAN:
            return result
    return _checked(request, objective, assignment, status, solver_status)


def _checked(
    request: ScheduleRequest,
    objective: "_Objective",
    assignment: Assignment,
    status: SolveStatus,
    solver_status: str,
) -> SolveResult:
    """Turn a slot assignment into sessions and release it only if it validates.

    A triage plan that leaves work unplanned is checked as a partial plan and
    labelled ``TRIAGE`` with its shortfalls; one that plans everything is
    checked, and labelled, as a complete plan.
    """
    slots = objective.slots
    sessions = tuple(
        sorted(
            (
                Session(task_id, slots.starts[index], slots.starts[index] + BLOCK)
                for task_id, indexes in assignment.items()
                for index in indexes
            ),
            key=lambda session: (session.start, session.task_id),
        )
    )
    shortfalls = task_shortfalls(request, sessions) if objective.triage else ()
    violations = validate_schedule(request, sessions, partial=bool(shortfalls))
    if violations:
        return SolveResult(
            SolveStatus.INVALID_PLAN, solver_status, violations=violations
        )
    if shortfalls:
        return SolveResult(
            SolveStatus.TRIAGE, solver_status, sessions, shortfalls=shortfalls
        )
    return SolveResult(status, solver_status, sessions)


def _contiguous(
    request: ScheduleRequest, objective: "_Objective", assignment: Assignment
) -> Assignment:
    """Regroup each local day's unretained blocks into one run per task.

    The objective depends only on which slots are used (their soft costs and
    each day's load), how many blocks each task gets (the triage shortfall),
    how many each task gets on each local day (a task's own costs, such as an
    exam's spacing, depend only on the day; see ``_Objective.task_cost``)
    and which (task, slot) pairs keep a previous block. So within one local
    day the blocks that keep nothing can change hands at no cost, as long as
    each task keeps as many of them on that day: per-task, per-day counts and
    the set of used slots are unchanged, so are the daily limits, study
    windows and triage shortfalls.

    Each day's such blocks are dealt out in time order as runs, one task at a
    time, earliest (tightened) horizon first among the tasks whose same-day
    prerequisites have had their run. Ranking uses horizons tightened for
    prerequisites even in triage, so a prerequisite is not crowded out by
    unrelated work its dependent is waiting on. Retained blocks and blocks
    across local midnight stay put. A day whose regrouping would end a block
    after its task's deadline or put a dependent block before a prerequisite
    block, or that would not leave the day with fewer sessions (a run can
    straddle a gap in the used blocks), keeps its blocks as solved, and the
    whole regrouping is dropped if it would somehow cost more. The caller
    still revalidates the result.
    """
    slots = objective.slots
    # Outside triage the horizons are already tightened.
    limits = (
        _tightened_limits(request, slots.limits) if objective.triage else slots.limits
    )
    tasks = {task.id: task for task in request.tasks if task.id in limits}
    prerequisites = {
        task_id: tuple(p for p in task.prerequisite_ids if p in tasks)
        for task_id, task in tasks.items()
    }
    owner = {
        index: task_id for task_id, indexes in assignment.items() for index in indexes
    }
    by_day: dict[int, list[int]] = {}
    # Every used slot of each day, pinned or not, to count its sessions.
    used: dict[int, list[int]] = {}
    for index in sorted(owner):
        day = slots.days[index]
        if day < 0:
            continue
        used.setdefault(day, []).append(index)
        if not objective.pinned(owner[index], index):
            by_day.setdefault(day, []).append(index)
    result = {task_id: set(indexes) for task_id, indexes in assignment.items()}
    for day, indexes in by_day.items():
        counts = Counter(owner[index] for index in indexes)
        free = iter(indexes)
        trial = {
            task_id: chosen.difference(indexes) for task_id, chosen in result.items()
        }
        while counts:
            ready = [
                task_id
                for task_id in counts
                if not any(p in counts for p in prerequisites[task_id])
            ]
            task_id = min(ready, key=lambda key: (limits[key], tasks[key].due, key))
            trial[task_id].update(next(free) for _ in range(counts.pop(task_id)))
        if _keeps_rules(slots, tasks, prerequisites, trial) and _sessions(
            slots, trial, used[day]
        ) < _sessions(slots, result, used[day]):
            result = trial
    if objective.value(result) > objective.value(assignment):
        return assignment
    return result


def _sessions(slots: _Slots, assignment: Assignment, indexes: Sequence[int]) -> int:
    """Count sessions (runs of back-to-back blocks of one task) among slots.

    ``indexes`` are used slots in chronological order; a session ends when
    the task changes or the next block does not start as this one ends.
    """
    members = set(indexes)
    owner = {
        index: task_id
        for task_id, chosen in assignment.items()
        for index in chosen & members
    }
    count = 0
    before: int | None = None
    for index in indexes:
        if (
            before is None
            or owner[before] != owner[index]
            or slots.starts[before] + BLOCK != slots.starts[index]
        ):
            count += 1
        before = index
    return count


def _keeps_rules(
    slots: _Slots,
    tasks: Mapping[str, Task],
    prerequisites: Mapping[str, Sequence[str]],
    assignment: Assignment,
) -> bool:
    """Check the deadline and prerequisite order of a regrouped assignment.

    Slots are chronological and never overlap, so a prerequisite's last slot
    index below the dependent's first means its blocks all end first.
    """
    for task_id, indexes in assignment.items():
        if not indexes:
            continue
        if slots.starts[max(indexes)] + BLOCK > tasks[task_id].due:
            return False
        first = min(indexes)
        if any(
            max(assignment.get(p, ()), default=-1) >= first
            for p in prerequisites[task_id]
        ):
            return False
    return True


def _deadline_ranks(tasks: Sequence[Task]) -> dict[str, int]:
    """Rank tasks by deadline, latest first: the last-due task is 0.

    Tasks due at the same instant share a rank. Triage uses it to choose which
    of several equally important tasks absorbs a shortfall (see
    ``_Objective.build``).
    """
    later_first = sorted({task.due for task in tasks}, reverse=True)
    position = {due: rank for rank, due in enumerate(later_first)}
    return {task.id: position[task.due] for task in tasks}


def _slots(request: ScheduleRequest, *, triage: bool = False) -> _Slots:
    """Collect free blocks, their soft costs, local days and task horizons."""
    starts = request.free_block_starts()
    days = [(start, end) for _, start, end in request.local_days()]
    # Free blocks are rest time only when the student allowed it once.
    rested = (
        {start for start, _ in request.rest_block_starts()}
        if request.rest_allowed_once
        else set()
    )
    night: list[bool] = []
    costs: list[int] = []
    day_index: list[int] = []
    # Exams grow every tier so spacing never buys a heavier tier (_Tiers).
    tiers = _tiers(request)
    for start in starts:
        dark = is_night(start, request.timezone)
        rest = start in rested
        # Greedy hints and head starts avoid rest blocks as they do night.
        night.append(dark or rest)
        costs.append(
            (start - request.window_start) // _HOUR
            + dark * tiers.night
            + rest * tiers.rest
        )
        day_index.append(
            next(
                (
                    offset
                    for offset, (day_start, day_end) in enumerate(days)
                    if day_start <= start and start + BLOCK <= day_end
                ),
                -1,
            )
        )
    offsets = {day_start: offset for offset, (day_start, _) in enumerate(days)}
    day_caps = {
        offsets[day_start]: seconds // _BLOCK_SECONDS
        for _, day_start, _, seconds in request.daily_capacity()
    }
    ends = [start + BLOCK for start in starts]
    deadline_limits = {
        task.id: bisect_right(ends, task.due)
        for task in request.tasks
        if task.required_blocks
    }
    return _Slots(
        starts,
        tuple(costs),
        tuple(night),
        tuple(day_index),
        day_caps,
        len(days),
        deadline_limits if triage else _tightened_limits(request, deadline_limits),
        tuple((day_start - request.window_start) // _HOUR for day_start, _ in days),
        tiers,
    )


def _tightened_limits(
    request: ScheduleRequest, limits: Mapping[str, int]
) -> dict[str, int]:
    """Shrink each prerequisite's horizon so its dependents still fit afterwards.

    All of a dependent D's blocks follow all of its prerequisite P's blocks and
    lie in D's first ``limit(D)`` slots, so P must finish within the first
    ``limit(D) - blocks(D)`` slots. Dependents are processed before their
    prerequisites, so tightening propagates along chains. Only tasks with
    remaining work constrain each other, as in the validator.
    """
    tightened = dict(limits)
    graph = {
        task.id: tuple(p for p in task.prerequisite_ids if p in limits)
        for task in request.tasks
        if task.id in limits
    }
    blocks = {task.id: task.required_blocks for task in request.tasks}
    order = list(TopologicalSorter(graph).static_order())
    for task_id in reversed(order):
        for prerequisite_id in graph.get(task_id, ()):
            room = max(0, tightened[task_id] - blocks[task_id])
            tightened[prerequisite_id] = min(tightened[prerequisite_id], room)
    return tightened


@dataclass(frozen=True)
class _Objective:
    """The lexicographic objective shared by the flow, the hints and CP-SAT.

    Minimize ``unplanned + quality - weight * retained``. ``quality`` is at
    most ``max_quality`` and ``weight = 2 * max_quality + 1``, so one more
    retained block always outweighs any quality difference, and a solution
    within ``max_quality`` of a lower bound has the best attainable retention.

    ``caps`` holds the most blocks each task with work may get: exactly its
    required blocks, or for triage at most that and its horizon. Without
    triage ``unplanned`` is zero. With triage it is the sum over tasks of
    ``skip[task] * (caps[task] - planned blocks)``, where ``skip`` is the
    task's importance weight times ``weight * blocks + 2 * max_quality + 1``.
    The rest of the objective varies by at most ``weight * blocks +
    max_quality``, so one less weighted unplanned block outweighs any
    retention and quality difference, and a solution within ``max_quality``
    of a lower bound also has the least attainable weighted shortfall.

    ``paced`` tasks (due after the window) are capped at their head-start
    target in both modes, and their ``skip`` is ``_head_start_cost``: part of
    the quality, which therefore also counts each missed head-start block and
    the earlier-day tie-break of each planned one (``max_quality`` covers
    both). Without paced tasks every weight is exactly as before.

    Previous head-start blocks (``kept``) are not retained, but they break
    ties: when a replan has any it can keep, every quality cost (slot, load,
    earlier-day and missed head-start costs) is multiplied by ``scale``, one
    more than the most such blocks a plan can keep, and each one kept takes 1
    off. Distinct quality values then differ by at least ``scale``, more
    than the whole bonus, so the bonus only chooses among plans of equal
    quality: two head starts that tie on cost keep their previous blocks
    instead of swapping them, and the best attainable quality is unchanged.
    ``max_quality`` covers the scaled quality plus the bonus. With nothing
    to keep ``scale`` is 1 and every weight is exactly as before.

    ``spacing`` holds each exam's review pattern (``scheduling.spacing``).
    An exam's blocks leave out their day's starting wait (``task_cost``),
    and each local day's count of them adds its ``DayRule`` cost, scaled
    like all quality; ``max_quality`` covers each block's largest marginal
    spacing cost. Without exams every weight is exactly as before.
    """

    slots: _Slots
    preferred: frozenset[tuple[str, datetime]]
    weight: int
    max_quality: int
    retaining: bool
    caps: Mapping[str, int]
    triage: bool = False
    skip: Mapping[str, int] = field(default_factory=dict)
    paced: frozenset[str] = frozenset()
    kept: frozenset[tuple[str, datetime]] = frozenset()
    scale: int = 1
    spacing: Mapping[str, SpacingPlan] = field(default_factory=dict)

    @classmethod
    def build(
        cls,
        request: ScheduleRequest,
        slots: _Slots,
        previous: Sequence[Session],
        *,
        triage: bool = False,
    ) -> "_Objective":
        """Match previous future blocks by task and UTC start and size the weights.

        Previous head-start blocks are not retained: retention outweighs all
        quality, so keeping one could push new deadline work into the night
        or past six hours. Head starts are placed afresh by cost, and only
        ties between equally good plans go to their previous blocks. For the
        same reason previous blocks in rest time are neither retained nor
        tie-broken when rest is allowed once.
        """
        targets = request.head_start_targets()
        # Rest time allowed once is a last resort: a previous block there is
        # not retained (retention outweighs _REST_COST), so it moves out
        # whenever other time is free.
        rested = (
            {start for start, _ in request.rest_block_starts()}
            if request.rest_allowed_once
            else set()
        )
        future = {
            session
            for session in normalize_future_sessions(previous, request.now)
            if session.start not in rested
        }
        preferred = frozenset(
            (session.task_id, session.start)
            for session in future
            if session.task_id not in targets
        )
        index_of = {start: index for index, start in enumerate(slots.starts)}
        retaining = any(
            index_of.get(start, len(slots.starts)) < slots.limits.get(task_id, 0)
            for task_id, start in preferred
        )
        caps = {
            task.id: min(targets[task.id], slots.limits[task.id])
            if task.id in targets
            else min(task.required_blocks, slots.limits[task.id])
            if triage
            else task.required_blocks
            for task in request.tasks
            if task.required_blocks
        }
        blocks = sum(caps.values())
        if triage:
            # At most one block per slot is planned, however much is needed.
            blocks = min(blocks, len(slots.starts))
        # Each block adds at most the dearest slot plus the top tier's cost.
        top_tier = len(LOAD_TIERS) * slots.tiers.tier
        head_starts = {
            task.id: _head_start_cost(task.importance, slots.tiers)
            for task in request.tasks
            if task.id in targets
        }
        spacing = _spacing_plans(request, slots, caps, targets, triage=triage)
        # A paced block also adds its earlier-day tie-break when planned, or
        # its head-start cost when not; an exam block at most its largest
        # marginal spacing cost (leaving out its day's wait only lowers it).
        max_quality = (
            blocks * (max(slots.costs, default=0) + top_tier)
            + sum(
                caps[task_id] * (WINDOW_DAYS - 1 + cost)
                for task_id, cost in head_starts.items()
            )
            + sum(
                caps[task_id] * (OFF_PATTERN_COST + OVER_CAP_COST)
                for task_id in spacing
            )
        )
        kept = frozenset(
            (session.task_id, session.start)
            for session in future
            if session.task_id in targets
            and session.task_id in caps
            and index_of.get(session.start, len(slots.starts))
            < slots.limits[session.task_id]
        )
        # The most previous head-start blocks any plan can keep: each task
        # keeps at most its cap, and each slot holds at most one block (a
        # malformed previous plan may list one slot for several tasks).
        keepable = min(
            sum(
                min(caps[task_id], sum(1 for owner, _ in kept if owner == task_id))
                for task_id in head_starts
            ),
            len({start for _, start in kept}),
        )
        scale = keepable + 1
        max_quality = scale * max_quality + keepable
        head_starts = {task_id: scale * cost for task_id, cost in head_starts.items()}
        weight = 2 * max_quality + 1
        skip: dict[str, int] = {}
        if triage:
            unit = weight * blocks + 2 * max_quality + 1
            owed = [
                task
                for task in request.tasks
                if task.required_blocks and task.id not in head_starts
            ]
            # Among tasks of equal importance, the shortfall falls on the one
            # due last, so earlier deadlines stay whole. A step of ``unit``
            # per rank outweighs all retention and quality; ``span`` scales
            # the importance weight so no rank sum can outweigh one weight.
            ranks = _deadline_ranks(owed)
            span = 1 + sum(caps[task.id] * ranks[task.id] for task in owed)
            heaviest = unit * (span * max(IMPORTANCE_WEIGHTS.values()) + len(owed))
            # CP-SAT gets one term per eligible slot of each task, which can
            # outnumber its cap, so bound by whichever is larger.
            terms = sum(max(caps[task.id], slots.limits[task.id]) for task in owed)
            if heaviest * terms > _COST_LIMIT:
                # A huge request would push the summed costs towards the
                # solvers' 64-bit limit; keep plain importance weights then.
                ranks, span = {}, 1
            skip = {
                task.id: unit * (span * task.weight + ranks.get(task.id, 0))
                for task in request.tasks
                if task.required_blocks
            }
        skip.update(head_starts)
        return cls(
            slots,
            preferred,
            weight,
            max_quality,
            retaining,
            caps,
            triage,
            skip,
            frozenset(head_starts),
            kept,
            scale,
            spacing,
        )

    def complete(self, request: ScheduleRequest, assignment: Assignment) -> bool:
        """Report whether an assignment is a whole plan rather than a partial hint.

        Every task needs exactly its blocks, except in triage, where any
        assignment built within the caps and hard rules is a plan (the
        validator still checks it before release). A head start (a paced
        task) is never required. Every pin must be present even in triage.
        """
        starts = self.slots.starts
        for pin in request.pinned_sessions:
            index = bisect_left(starts, pin.start)
            if (
                index == len(starts)
                or starts[index] != pin.start
                or index not in assignment.get(pin.task_id, ())
            ):
                return False
        return self.triage or all(
            len(assignment.get(task.id, ())) == task.required_blocks
            for task in request.tasks
            if task.id not in self.paced
        )

    def retained(self, task_id: str, index: int) -> bool:
        """Report whether placing the task in this slot keeps a previous block."""
        return (task_id, self.slots.starts[index]) in self.preferred

    def keeps_head_start(self, task_id: str, index: int) -> bool:
        """Report whether this slot keeps a previous head-start block (a tie-break)."""
        return (task_id, self.slots.starts[index]) in self.kept

    def pinned(self, task_id: str, index: int) -> bool:
        """Report whether the slot keeps any previous block, retained or tie-broken."""
        return self.retained(task_id, index) or self.keeps_head_start(task_id, index)

    def earlier_day_cost(self, task_id: str, index: int) -> int:
        """Return a paced task's tie-break cost of a slot: more on earlier days.

        Blocks straddling local midnight belong to no day and cost nothing.
        """
        day = self.slots.days[index]
        if task_id not in self.paced or day < 0:
            return 0
        return WINDOW_DAYS - 1 - day

    def task_cost(self, task_id: str, index: int) -> int:
        """Return a task's own unscaled adjustment to a slot's cost.

        A paced task adds its earlier-day tie-break. An exam leaves out the
        wait before the slot's local day starts, so only its hour of the
        day is left and its review days come from its spacing pattern. Both
        depend only on the slot's day, so blocks of one day still swap
        between tasks at no cost. Other tasks add nothing.
        """
        cost = self.earlier_day_cost(task_id, index)
        day = self.slots.days[index]
        # A block across local midnight (day -1, only in zones with odd
        # offsets) belongs to no day, so it keeps its full wait and is avoided.
        if task_id in self.spacing and day >= 0:
            cost -= self.slots.day_bases[day]
        return cost

    def arc_cost(self, task_id: str, index: int) -> int:
        """Return the per-block cost of placing a task in a slot."""
        bonus = self.weight if self.retained(task_id, index) else 0
        bonus += 1 if self.keeps_head_start(task_id, index) else 0
        quality = self.slots.costs[index] + self.task_cost(task_id, index)
        return self.scale * quality - bonus

    def spacing_cost(self, assignment: Assignment) -> int:
        """Return the unscaled spacing cost of every exam's blocks per local day."""
        total = 0
        for task_id, plan in self.spacing.items():
            per_day = Counter(
                day
                for index in assignment.get(task_id, ())
                if (day := self.slots.days[index]) >= 0
            )
            total += sum(plan.rule(day).cost(count) for day, count in per_day.items())
        return total

    def value(self, assignment: Assignment) -> int:
        """Evaluate an assignment exactly as the flow and CP-SAT do."""
        slots = self.slots
        total = 0
        load: dict[int, int] = {}
        for task_id, indexes in assignment.items():
            for index in indexes:
                total += self.arc_cost(task_id, index)
                load[slots.days[index]] = load.get(slots.days[index], 0) + 1
        unplanned = sum(
            cost * (self.caps[task_id] - len(assignment.get(task_id, ())))
            for task_id, cost in self.skip.items()
        )
        return (
            total
            + unplanned
            + self.scale
            * (
                sum(
                    slots.tiers.load_cost(count)
                    for day, count in load.items()
                    if day >= 0
                )
                + self.spacing_cost(assignment)
            )
        )


def _spacing_plans(
    request: ScheduleRequest,
    slots: _Slots,
    caps: Mapping[str, int],
    targets: Mapping[str, int],
    *,
    triage: bool,
) -> dict[str, SpacingPlan]:
    """Pick each exam's review pattern from its free days (``plan_spacing``).

    An exam's free days are the local days holding a daytime slot within its
    horizon, on a day whose daily limit leaves room. It reviews its cap: its
    remaining blocks, or a head start's target (which has no light last day,
    since the exam itself is after the window). Outside triage every earlier
    step (each prerequisite, transitively) is planned in full before the
    exam, so its first possible slot comes after that many slots, and days
    before it are not free days for review.
    """
    plans: dict[str, SpacingPlan] = {}
    tasks = {task.id: task for task in request.tasks}
    for task in request.tasks:
        if not task.is_exam or task.id not in caps:
            continue
        earlier: set[str] = set()
        pending = [p for p in task.prerequisite_ids if p in caps]
        while pending and not triage:
            step = pending.pop()
            if step not in earlier:
                earlier.add(step)
                pending.extend(p for p in tasks[step].prerequisite_ids if p in caps)
        first = sum(caps[step] for step in earlier) if not triage else 0
        available = sorted(
            {
                day
                for index in range(first, slots.limits[task.id])
                if (day := slots.days[index]) >= 0
                and not slots.night[index]
                and slots.day_caps.get(day, 1) > 0
            }
        )
        plan = plan_spacing(caps[task.id], available, light_last=task.id not in targets)
        if plan is not None:
            plans[task.id] = plan
    return plans


def _flow_assignment(
    request: ScheduleRequest, slots: _Slots, objective: _Objective
) -> tuple[Assignment, int] | None:
    """Solve the prerequisite-free relaxation as a min-cost flow.

    Returns None when the maximum flow cannot carry every required block,
    which proves the request infeasible, and raises ``_FlowError`` when
    OR-Tools does not report an optimal solve, which proves nothing. Otherwise
    returns the assignment and its cost, a lower bound on the full objective.
    Without prerequisites the assignment is optimal. Requires every slot to
    lie within one local day.
    For triage each task's unplanned blocks bypass the slots straight to the
    sink at the task's ``skip`` cost, so the flow always carries everything;
    a head start's unplanned blocks bypass them the same way in every mode.
    """
    tasks = [task for task in request.tasks if task.required_blocks]
    flow = min_cost_flow.SimpleMinCostFlow()
    source, sink = 0, 1
    slot_base = 2 + len(tasks)
    day_base = slot_base + len(slots.starts)
    # An exam reaches its slots through one node per local day, whose
    # parallel arcs from the task carry its convex spacing cost there.
    next_node = day_base + slots.day_count
    arcs: list[tuple[str, int, int]] = []
    for offset, task in enumerate(tasks):
        cap = objective.caps[task.id]
        flow.add_arc_with_capacity_and_unit_cost(source, 2 + offset, cap, 0)
        if task.id in objective.skip:
            flow.add_arc_with_capacity_and_unit_cost(
                2 + offset, sink, cap, objective.skip[task.id]
            )
        exam_days = _exam_day_nodes(flow, objective, task.id, 2 + offset, next_node)
        next_node += len(exam_days)
        for index in range(slots.limits[task.id]):
            arc = flow.add_arc_with_capacity_and_unit_cost(
                exam_days.get(slots.days[index], 2 + offset),
                slot_base + index,
                1,
                objective.arc_cost(task.id, index),
            )
            arcs.append((task.id, index, int(arc)))
    for index, day in enumerate(slots.days):
        flow.add_arc_with_capacity_and_unit_cost(
            slot_base + index, day_base + day, 1, 0
        )
    for day in range(slots.day_count):
        available = slots.days.count(day)
        cap = min(available, slots.day_caps.get(day, available))
        # Parallel day -> sink arcs, one per load tier with rising unit cost;
        # min-cost flow fills the cheaper tiers first, so this is exact.
        edges = (0, *LOAD_TIERS, cap)
        for tier, (low, high) in enumerate(pairwise(edges)):
            if min(high, cap) > low:
                flow.add_arc_with_capacity_and_unit_cost(
                    day_base + day,
                    sink,
                    min(high, cap) - low,
                    objective.scale * tier * slots.tiers.tier,
                )
    total = sum(objective.caps[task.id] for task in tasks)
    flow.set_node_supply(source, total)
    flow.set_node_supply(sink, -total)
    if (
        flow.solve_max_flow_with_min_cost() != flow.OPTIMAL
        or flow.optimal_cost() >= _INT64_MAX
    ):
        # A failed solve, or a cost saturated at the int64 limit (costs past
        # OR-Tools' range), leaves a short or meaningless flow that proves
        # nothing; CP-SAT decides instead.
        raise _FlowError
    if int(flow.maximum_flow()) < total:
        return None
    assignment: Assignment = {}
    for task_id, index, arc in arcs:
        if int(flow.flow(arc)):
            assignment.setdefault(task_id, set()).add(index)
    return assignment, int(flow.optimal_cost())


def _exam_day_nodes(
    flow: min_cost_flow.SimpleMinCostFlow,
    objective: _Objective,
    task_id: str,
    task_node: int,
    first_node: int,
) -> dict[int, int]:
    """Add an exam's per-day nodes to the flow and return them by day.

    Each local day in the exam's horizon gets the next node from
    ``first_node`` on, joined to the task by one arc per run of its spacing
    rule's marginal cost (``DayRule.segments``), cheapest first. Other tasks
    get no nodes.
    """
    plan = objective.spacing.get(task_id)
    if plan is None:
        return {}
    slots = objective.slots
    nodes: dict[int, int] = {}
    for day, available in sorted(Counter(slots.days[: slots.limits[task_id]]).items()):
        nodes[day] = first_node + len(nodes)
        for capacity, marginal in plan.rule(day).segments(available):
            flow.add_arc_with_capacity_and_unit_cost(
                task_node, nodes[day], capacity, objective.scale * marginal
            )
    return nodes


def _relabel(
    request: ScheduleRequest,
    slots: _Slots,
    relaxed: Assignment,
    *,
    triage: bool = False,
) -> Assignment | None:
    """Reassign tasks within the relaxation's slots so prerequisites come first.

    Without exams or head starts, quality depends only on which slots are
    used, so a relabelling that keeps every horizon and prerequisite has the
    relaxation's quality (with them it may differ, and the caller compares
    values before trusting it as optimal). Each slot, in
    time order, keeps its relaxed task when that task is ready (all
    prerequisites placed), which preserves retained blocks; otherwise it goes
    to the ready task with the earliest tightened horizon. Each task gets as
    many blocks as the relaxation gave it. Returns None when some slot cannot
    be used; for triage that slot is left empty instead.
    """
    order = _edf_order(request, slots)
    owner = {
        index: task_id for task_id, indexes in relaxed.items() for index in indexes
    }
    remaining = {task.id: len(relaxed.get(task.id, ())) for task in order}
    assignment: Assignment = {}
    for index in sorted(owner):
        ready = [
            task
            for task in order
            if remaining[task.id]
            and index < slots.limits[task.id]
            and all(not remaining.get(p, 0) for p in task.prerequisite_ids)
        ]
        if not ready:
            if triage:
                continue
            return None
        task = next((item for item in ready if item.id == owner[index]), ready[0])
        remaining[task.id] -= 1
        assignment.setdefault(task.id, set()).add(index)
    return assignment


def _best_hint(
    request: ScheduleRequest,
    objective: _Objective,
    candidates: Sequence[Assignment | None],
) -> Assignment | None:
    """Pick the cheapest complete candidate; fall back to any partial one."""
    complete = [
        candidate
        for candidate in candidates
        if candidate is not None and objective.complete(request, candidate)
    ]
    if complete:
        return min(complete, key=objective.value)
    return next((candidate for candidate in candidates if candidate), None)


def _repair(request: ScheduleRequest, objective: _Objective) -> Assignment | None:
    """Keep every still-usable previous block, then refill displaced work.

    Previous blocks stay when their slot is free, within the task's horizon,
    the day's cap and the task's remaining blocks, and after every
    prerequisite's kept blocks. Missing blocks then go, prerequisites first,
    to the cheapest free slots after the task's prerequisites; a dependent's
    kept blocks that a refilled prerequisite now overtakes are refilled in
    turn. Returns None when some work cannot be refilled, except for triage
    and head starts, which keep whatever fits.
    """
    slots = objective.slots
    if not objective.retaining:
        return None
    tasks = {task.id: task for task in request.tasks if task.required_blocks}
    graph = {
        task_id: tuple(p for p in task.prerequisite_ids if p in tasks)
        for task_id, task in tasks.items()
    }
    # Head starts have no prerequisite links, so refilling them last keeps a
    # topological order and leaves the cheapest slots to deadline work.
    order = sorted(
        TopologicalSorter(graph).static_order(),
        key=lambda task_id: task_id in objective.paced,
    )
    dependents: dict[str, list[str]] = {task_id: [] for task_id in tasks}
    for task_id, prerequisites in graph.items():
        for prerequisite_id in prerequisites:
            dependents[prerequisite_id].append(task_id)
    load: dict[int, int] = {}
    kept: Assignment = {task_id: set() for task_id in tasks}
    for task_id in order:
        after = max((max(kept[p], default=-1) for p in graph[task_id]), default=-1)
        for index in range(after + 1, slots.limits[task_id]):
            day = slots.days[index]
            if (
                len(kept[task_id]) < objective.caps[task_id]
                and objective.retained(task_id, index)
                and load.get(day, 0) < slots.day_caps.get(day, len(slots.starts))
            ):
                kept[task_id].add(index)
                load[day] = load.get(day, 0) + 1
    used = set().union(*kept.values())
    for task_id in order:
        low = max((max(kept[p], default=-1) for p in graph[task_id]), default=-1)
        for index in [index for index in kept[task_id] if index <= low]:
            # A refilled prerequisite now ends later; refill these blocks too.
            kept[task_id].discard(index)
            used.discard(index)
            load[slots.days[index]] -= 1
        missing = objective.caps[task_id] - len(kept[task_id])
        free = sorted(
            (
                index
                for index in range(low + 1, slots.limits[task_id])
                if index not in used
            ),
            key=lambda index: (
                slots.costs[index],
                not objective.keeps_head_start(task_id, index),
                index,
            ),
        )
        for index in free:
            day = slots.days[index]
            if missing and load.get(day, 0) < slots.day_caps.get(
                day, len(slots.starts)
            ):
                kept[task_id].add(index)
                used.add(index)
                load[day] = load.get(day, 0) + 1
                missing -= 1
        if missing and not objective.triage and task_id not in objective.paced:
            return None
    return kept


def _edf_order(request: ScheduleRequest, slots: _Slots) -> list[Task]:
    """Order tasks with work by (tightened) horizon, then deadline and ID."""
    return sorted(
        (task for task in request.tasks if task.required_blocks),
        key=lambda task: (slots.limits[task.id], task.due, task.id),
    )


def _greedy_assignment(
    request: ScheduleRequest, slots: _Slots, objective: _Objective
) -> Assignment:
    """Assign blocks earliest-(tightened)-deadline-first as a CP-SAT hint.

    The first attempt uses daytime slots only; if it cannot place every block
    the second uses all slots. A task may take a slot before its horizon,
    within the day's remaining cap, once every prerequisite is fully placed
    earlier. Head starts get up to their target in daytime only and are not
    needed for a full pass. The result may be partial; CP-SAT repairs or
    completes it.
    """
    order = _edf_order(request, slots)
    assignment: Assignment = {}
    for allow_night in (False, True):
        assignment, placed_all = _greedy_pass(objective, order, allow_night=allow_night)
        if placed_all:
            break
    return assignment


def _greedy_candidates(
    request: ScheduleRequest, slots: _Slots, objective: _Objective
) -> tuple[Assignment, ...]:
    """Build the greedy CP-SAT hints: EDF, plus importance-first for triage.

    Triage keeps all four passes (EDF or importance first, with and without
    night slots), since a partial pass is still a plan; the cheapest is used.
    """
    if not objective.triage:
        return (_greedy_assignment(request, slots, objective),)
    edf = _edf_order(request, slots)
    # sorted is stable, so equally important tasks keep their EDF order; head
    # starts still come after all deadline work.
    important_first = sorted(
        edf, key=lambda task: (task.id in objective.paced, -task.weight)
    )
    return tuple(
        _greedy_pass(objective, order, allow_night=night)[0]
        for order in (edf, important_first)
        for night in (False, True)
    )


def _greedy_pass(
    objective: _Objective, order: Sequence[Task], *, allow_night: bool
) -> tuple[Assignment, bool]:
    """Fill slots in time order with the first ready task in ``order``.

    A task takes a slot before its horizon, within the day's remaining cap,
    and up to its cap (``objective.caps``), once every prerequisite is placed
    earlier: fully, or for triage as fully as it will be (its horizon has
    passed). Head starts (``objective.paced``) never take night slots.
    Returns the assignment and whether every cap except the head starts'
    was filled.
    """
    slots, triage, optional = objective.slots, objective.triage, objective.paced
    remaining = {task.id: objective.caps[task.id] for task in order}
    last = dict.fromkeys(remaining, -1)
    load: dict[int, int] = {}
    assignment: Assignment = {}
    for index in range(len(slots.starts)):
        day = slots.days[index]
        if (
            (slots.night[index] and not allow_night)
            or load.get(day, 0) >= slots.day_caps.get(day, len(slots.starts))
            # A block across local midnight counts toward two days' limits;
            # triage hints must be valid plans, so they leave it to CP-SAT.
            or (triage and day < 0)
        ):
            continue
        for task in order:
            ready = all(
                (
                    remaining.get(prerequisite, 0) == 0
                    or (triage and index >= slots.limits.get(prerequisite, 0))
                )
                and last.get(prerequisite, -1) < index
                for prerequisite in task.prerequisite_ids
            )
            if task.id in optional and slots.night[index]:
                continue
            if remaining[task.id] and index < slots.limits[task.id] and ready:
                remaining[task.id] -= 1
                last[task.id] = index
                assignment.setdefault(task.id, set()).add(index)
                load[day] = load.get(day, 0) + 1
                break
    return assignment, not any(
        left for task_id, left in remaining.items() if task_id not in optional
    )


@dataclass
class _Encoding:
    """The CP-SAT model and the variables needed to hint and decode it.

    ``choices[task][i]`` selects slot ``i`` for the task; each row covers the
    slots within the task's horizon. ``overloads[(day, tier)]`` measures the
    day's blocks above that load tier and ``chains`` hold prerequisite prefix
    chains. ``spreads[(task, day, threshold)]`` measures an exam's blocks on
    a local day above one step of its spacing rule.
    """

    model: cp_model.CpModel
    slots: _Slots
    choices: dict[str, list[cp_model.IntVar]]
    overloads: dict[tuple[int, int], cp_model.IntVar] = field(default_factory=dict)
    chains: dict[str, list[cp_model.IntVar]] = field(default_factory=dict)
    spreads: dict[tuple[str, int, int], cp_model.IntVar] = field(default_factory=dict)

    def add_hint(self, hint: Assignment) -> None:
        """Hint every variable, including auxiliaries, from a slot assignment."""
        load: dict[int, int] = {}
        per_task: dict[tuple[str, int], int] = {}
        for task_id, row in self.choices.items():
            chosen = hint.get(task_id, set())
            for index, selected in enumerate(row):
                self.model.add_hint(selected, index in chosen)
            for index in chosen:
                day = self.slots.days[index]
                load[day] = load.get(day, 0) + 1
                per_task[(task_id, day)] = per_task.get((task_id, day), 0) + 1
        for (day, tier), overload in self.overloads.items():
            self.model.add_hint(overload, max(0, load.get(day, 0) - tier))
        for (task_id, day, threshold), spread in self.spreads.items():
            count = per_task.get((task_id, day), 0)
            self.model.add_hint(spread, max(0, count - threshold))
        for task_id, active in self.chains.items():
            last = max(hint.get(task_id, set()), default=-1)
            for index, variable in enumerate(active):
                self.model.add_hint(variable, index <= last)


def _encode(
    request: ScheduleRequest, slots: _Slots, objective: _Objective
) -> _Encoding:
    """Build hard constraints and the lexicographic objective (see _Objective)."""
    model = cp_model.CpModel()
    tasks = [task for task in request.tasks if task.required_blocks]
    encoding = _Encoding(
        model,
        slots,
        {
            task.id: [
                model.new_bool_var(f"{task.id}@{index}")
                for index in range(slots.limits[task.id])
            ]
            for task in tasks
        },
    )
    for task in tasks:
        planned = cp_model.LinearExpr.sum(encoding.choices[task.id])
        if objective.triage or task.id in objective.paced:
            model.add(planned <= objective.caps[task.id])
        else:
            model.add(planned == task.required_blocks)
    for index in range(len(slots.starts)):
        in_slot = [row[index] for row in encoding.choices.values() if index < len(row)]
        if len(in_slot) > 1:
            model.add_at_most_one(in_slot)
    if request.pinned_sessions:
        indices = {start: index for index, start in enumerate(slots.starts)}
        for pin in request.pinned_sessions:
            row = encoding.choices.get(pin.task_id, [])
            slot = indices.get(pin.start, len(slots.starts))
            model.add(row[slot] == 1 if slot < len(row) else False)
    _add_prerequisites(encoding, request)
    _add_daily_limits(encoding, request)
    retained = [
        selected
        for task_id, row in encoding.choices.items()
        for index, selected in enumerate(row)
        if objective.retained(task_id, index)
    ]
    kept = [
        selected
        for task_id, row in encoding.choices.items()
        for index, selected in enumerate(row)
        if objective.keeps_head_start(task_id, index)
    ]
    cost = (
        objective.scale * _quality(encoding)
        - objective.weight * cp_model.LinearExpr.sum(retained)
        - cp_model.LinearExpr.sum(kept)
    )
    skipped = [task for task in tasks if task.id in objective.skip]
    if skipped:
        cost += sum(
            objective.skip[task.id] * objective.caps[task.id] for task in skipped
        ) - cp_model.LinearExpr.weighted_sum(
            [selected for task in skipped for selected in encoding.choices[task.id]],
            [
                objective.skip[task.id]
                for task in skipped
                for _ in encoding.choices[task.id]
            ],
        )
    # Every paced slot is listed, as before exams existed, so models without
    # exams are built exactly as they were.
    own = [
        (selected, objective.scale * extra)
        for task_id, row in encoding.choices.items()
        if task_id in objective.paced or task_id in objective.spacing
        for index, selected in enumerate(row)
        if (extra := objective.task_cost(task_id, index)) or task_id in objective.paced
    ]
    if own:
        cost += cp_model.LinearExpr.weighted_sum(
            [selected for selected, _ in own], [extra for _, extra in own]
        )
    spread = _spacing(encoding, objective)
    if spread is not None:
        cost += objective.scale * spread
    model.minimize(cost)
    return encoding


def _spacing(encoding: _Encoding, objective: _Objective) -> cp_model.LinearExpr | None:
    """Build every exam's per-day spacing cost (see ``DayRule``), or None.

    Blocks straddling local midnight belong to no day and add nothing.
    """
    slots = encoding.slots
    terms: list[cp_model.LinearExprT] = []
    for task_id, plan in objective.spacing.items():
        per_day: dict[int, list[cp_model.IntVar]] = {}
        for index, selected in enumerate(encoding.choices[task_id]):
            if slots.days[index] >= 0:
                per_day.setdefault(slots.days[index], []).append(selected)
        for day, chosen in per_day.items():
            rule = plan.rule(day)
            count = cp_model.LinearExpr.sum(chosen)
            if rule.base:
                terms.append(rule.base * count)
            for threshold, step in rule.steps:
                if len(chosen) <= threshold:
                    continue
                over = encoding.model.new_int_var(
                    0, len(chosen) - threshold, f"spread:{task_id}:{day}:{threshold}"
                )
                encoding.model.add(over >= count - threshold)
                encoding.spreads[(task_id, day, threshold)] = over
                terms.append(step * over)
    return cp_model.LinearExpr.sum(terms) if terms else None


def _quality(encoding: _Encoding) -> cp_model.LinearExpr:
    """Build the soft cost: waiting, night blocks and heavy local days."""
    slots = encoding.slots
    terms: list[cp_model.LinearExprT] = []
    per_day: dict[int, list[cp_model.IntVar]] = {}
    for row in encoding.choices.values():
        for index, selected in enumerate(row):
            terms.append(slots.costs[index] * selected)
            per_day.setdefault(slots.days[index], []).append(selected)
    for day, chosen in per_day.items():
        available = slots.days.count(day)
        for tier in LOAD_TIERS:
            if day < 0 or available <= tier:
                continue
            overload = encoding.model.new_int_var(
                0, available - tier, f"overload:{day}:{tier}"
            )
            encoding.model.add(overload >= cp_model.LinearExpr.sum(chosen) - tier)
            encoding.overloads[(day, tier)] = overload
            terms.append(slots.tiers.tier * overload)
    return cp_model.LinearExpr.sum(terms)


def _add_daily_limits(encoding: _Encoding, request: ScheduleRequest) -> None:
    """Constrain future work to remaining capacity on each local day.

    A slot inside one local day (``slots.days``) spends a whole block of that
    day's budget; one straddling local midnight (day -1) spends the seconds
    it overlaps each day. A day is only constrained when the work that could
    land on it exceeds its remaining budget.
    """
    slots = encoding.slots
    local_days = [(start, end) for _, start, end in request.local_days()]
    offsets = {start: offset for offset, (start, _) in enumerate(local_days)}
    # Per local day, in slot order: each overlapping slot and its seconds there.
    overlaps: dict[int, list[tuple[int, int]]] = {}
    for index, day in enumerate(slots.days):
        if day >= 0:
            overlaps.setdefault(day, []).append((index, _BLOCK_SECONDS))
            continue
        start = slots.starts[index]
        for offset, (day_start, day_end) in enumerate(local_days):
            seconds = (min(day_end, start + BLOCK) - max(day_start, start)) // SECOND
            if seconds > 0:
                overlaps.setdefault(offset, []).append((index, seconds))
    for _, day_start, _, limit_seconds in request.daily_capacity():
        overlapping = overlaps.get(offsets[day_start], [])
        variables: list[cp_model.IntVar] = []
        weights: list[int] = []
        for row in encoding.choices.values():
            for index, seconds in overlapping:
                if index >= len(row):
                    break
                variables.append(row[index])
                weights.append(seconds)
        if sum(weights) > limit_seconds:
            encoding.model.add(
                cp_model.LinearExpr.weighted_sum(variables, weights) <= limit_seconds
            )


def _add_prerequisites(encoding: _Encoding, request: ScheduleRequest) -> None:
    """Require every prerequisite's chosen blocks to precede dependent blocks.

    For prerequisite P, ``active[i]`` means "P still has a block at slot i or
    later". The chain is monotone (active[i] implies active[i - 1]), every P
    block at slot i forces active[i], and a dependent block at slot i forbids
    active[i]. Slots past P's horizon need no constraint: P cannot use them.
    """
    model = encoding.model
    for task in request.tasks:
        dependent = encoding.choices.get(task.id)
        if not dependent:
            continue
        for prerequisite_id in task.prerequisite_ids:
            blocks = encoding.choices.get(prerequisite_id)
            if not blocks:
                continue
            if prerequisite_id not in encoding.chains:
                active = [
                    model.new_bool_var(f"active:{prerequisite_id}@{index}")
                    for index in range(len(blocks))
                ]
                for index, selected in enumerate(blocks):
                    model.add_implication(selected, active[index])
                    if index:
                        model.add_implication(active[index], active[index - 1])
                encoding.chains[prerequisite_id] = active
            active = encoding.chains[prerequisite_id]
            for index, selected in enumerate(dependent[: len(active)]):
                model.add_implication(selected, ~active[index])
