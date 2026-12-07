"""Feasibility tests for the OR-Tools scheduling entry point."""

import unittest
from collections import Counter
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from itertools import count
from unittest.mock import patch
from zoneinfo import ZoneInfo

from ortools.graph.python import min_cost_flow
from ortools.sat.python import cp_model

from scheduling import solver
from scheduling.models import (
    BLOCK,
    BusyInterval,
    ScheduleRequest,
    Session,
    Task,
    TimeInterval,
)
from scheduling.solver import (
    DEFAULT_TIME_LIMIT_SECONDS,
    SolveStatus,
    is_night,
    solve_schedule,
)
from scheduling.validation import Violation, ViolationCode, validate_schedule


def instant(hour: int, minute: int = 0) -> datetime:
    """Build a UTC instant on the fixture day."""
    return datetime(2026, 11, 25, hour, minute, tzinfo=UTC)


def conflicting_replan() -> tuple[ScheduleRequest, tuple[Session, ...]]:
    """Return a replan whose new prerequisite contradicts the previous order.

    The flow relaxation (which ignores prerequisites) keeps both old blocks,
    but no valid plan can, so the solve has to fall through to CP-SAT.
    """
    request = ScheduleRequest(
        start_date=date(2026, 11, 25),
        timezone="America/New_York",
        now=instant(15),
        tasks=(
            Task("prep", instant(16, 30), 30),
            Task("lab", instant(16, 30), 30, prerequisite_ids=("prep",)),
        ),
        study_windows=(TimeInterval(instant(15), instant(16, 30)),),
    )
    previous = (
        Session("lab", instant(15), instant(15, 30)),
        Session("prep", instant(15, 30), instant(16)),
    )
    return request, previous


class SolverTests(unittest.TestCase):
    """Exercise exact-fill, infeasible, and unresolved schedule requests."""

    def setUp(self) -> None:
        """Set up three study blocks available before the final deadline."""
        self.request = ScheduleRequest(
            start_date=date(2026, 11, 25),
            timezone="America/New_York",
            now=instant(14),
            tasks=(Task("lab", instant(15, 30), 31), Task("essay", instant(16), 30)),
            busy=(
                BusyInterval(instant(14, 45), instant(14, 55)),
                BusyInterval(instant(14, 30), instant(15)),
            ),
        )

    def test_solves_multiple_tasks_at_exact_capacity(self) -> None:
        """Assign each task enough whole blocks without conflict."""
        result = solve_schedule(self.request)
        self.assertEqual(result.status, SolveStatus.FEASIBLE)
        self.assertEqual(
            result.sessions,
            (
                Session("lab", instant(14), instant(14, 30)),
                Session("lab", instant(15), instant(15, 30)),
                Session("essay", instant(15, 30), instant(16)),
            ),
        )
        self.assertEqual(validate_schedule(self.request, result.sessions), ())
        self.assertEqual(solve_schedule(self.request), result)

    def test_future_pin_overrules_the_earliest_slot_in_draft_and_triage(self) -> None:
        """Both solver paths treat an exact pin as a required assignment."""
        request = replace(self.request, tasks=(Task("lab", instant(16), 30),))
        pin = Session("lab", instant(15, 30), instant(16))
        self.assertNotIn(pin, solve_schedule(request).sessions)
        for triage in (False, True):
            with self.subTest(triage=triage):
                pinned = request.with_pins((pin,))
                solved = solve_schedule(pinned, triage=triage)
                self.assertEqual(solved.sessions, (pin,))
                self.assertEqual(validate_schedule(pinned, solved.sessions), ())

    def test_missing_pin_in_hint_gets_the_full_feasibility_budget(self) -> None:
        """A full task count alone cannot make a pinned hint feasible."""
        request = replace(self.request, tasks=(Task("lab", instant(16), 30),))
        pinned = request.with_pins((Session("lab", instant(15, 30), instant(16)),))
        with patch.object(solver, "_search", wraps=solver._search) as search:
            result = solve_schedule(pinned, deterministic_time_limit=5)
        self.assertEqual(result.sessions, pinned.pinned_sessions)
        self.assertEqual(search.call_args_list[0].args[-1].work, 5)

    def test_pin_blocks_prerequisite_even_when_the_pinned_time_is_clear(self) -> None:
        """Distinguish a pin blocking a complete plan from insufficient capacity."""
        request, previous = conflicting_replan()
        self.assertTrue(solve_schedule(request).sessions)
        pinned = request.with_pins(previous[:1])
        result = solve_schedule(pinned)
        self.assertEqual(result.status, SolveStatus.INFEASIBLE)
        self.assertEqual(result.solver_status, "PIN_CONFLICT")
        self.assertEqual(result.violations, (Violation(ViolationCode.PIN_PLAN, "lab"),))

    def test_infeasible_when_tasks_compete_for_the_same_blocks(self) -> None:
        """Reject a workload that fits each task individually and exceeds capacity."""
        request = replace(
            self.request,
            tasks=(Task("lab", instant(16), 60), Task("essay", instant(16), 60)),
        )
        result = solve_schedule(request)
        self.assertEqual(result.status, SolveStatus.INFEASIBLE)
        self.assertEqual(result.solver_status, "INFEASIBLE")
        self.assertEqual(result.sessions, ())

    def test_infeasible_when_effort_exceeds_the_solver_integer_range(self) -> None:
        """An impossible block count can be rejected without encoding it."""
        request = replace(self.request, tasks=(Task("lab", instant(16), 10**25),))
        result = solve_schedule(request)
        self.assertEqual(result.status, SolveStatus.INFEASIBLE)
        self.assertEqual(result.sessions, ())

    def test_ignores_partially_usable_blocks(self) -> None:
        """Exclude work already started, partially busy, and past a cutoff."""
        request = replace(
            self.request,
            now=instant(14, 1),
            busy=(BusyInterval(instant(14, 59), instant(15, 1)),),
            tasks=(Task("lab", instant(15, 59), 30),),
        )
        self.assertEqual(solve_schedule(request).status, SolveStatus.INFEASIBLE)

    def test_excludes_blocks_beyond_the_window(self) -> None:
        """Keep the last slot inside the window and exclude the next slot."""
        last_start = datetime(2026, 12, 9, 4, 30, tzinfo=UTC)
        end = datetime(2026, 12, 9, 5, tzinfo=UTC)
        request = replace(self.request, now=last_start, tasks=(Task("lab", end, 30),))
        self.assertEqual(
            solve_schedule(request).sessions, (Session("lab", last_start, end),)
        )
        later_due = Task("lab", end + timedelta(minutes=30), 30)
        beyond_window = replace(request, now=end, tasks=(later_due,))
        # Work due after the window only gets a head start, which is never
        # required, so a window with no slots left plans nothing at all.
        result = solve_schedule(beyond_window)
        self.assertEqual((result.status, result.sessions), (SolveStatus.FEASIBLE, ()))

    def test_zero_remaining_work_has_an_empty_feasible_schedule(self) -> None:
        """An already complete task does not occupy a block."""
        for tasks in ((), (Task("lab", instant(14), 0),)):
            with self.subTest(tasks=tasks):
                result = solve_schedule(replace(self.request, tasks=tasks))
                self.assertEqual(result.status, SolveStatus.FEASIBLE)
                self.assertEqual(result.sessions, ())

    def test_zero_time_limit_is_unresolved_without_a_complete_hint(self) -> None:
        """Exhausting the time budget does not constitute proof of infeasibility."""
        request, previous = conflicting_replan()
        with (
            patch("scheduling.solver._relabel", return_value=None),
            patch("scheduling.solver._repair", return_value=None),
            patch("scheduling.solver._greedy_assignment", return_value={}),
        ):
            result = solve_schedule(
                request, time_limit_seconds=0, preferred_sessions=previous
            )
        self.assertEqual(result.status, SolveStatus.UNRESOLVED)
        self.assertEqual(result.solver_status, "UNKNOWN")
        self.assertEqual(result.sessions, ())

    def test_zero_time_limit_returns_a_complete_valid_hint(self) -> None:
        """A validated plan already in hand is returned when CP-SAT runs out."""
        request, previous = conflicting_replan()
        for wall, work in ((0.0, None), (DEFAULT_TIME_LIMIT_SECONDS, 0.0)):
            with self.subTest(wall=wall, work=work):
                result = solve_schedule(
                    request,
                    preferred_sessions=previous,
                    time_limit_seconds=wall,
                    deterministic_time_limit=work,
                )
                self.assertEqual(result.status, SolveStatus.FEASIBLE)
                self.assertEqual(result.solver_status, "UNKNOWN")
                self.assertEqual(len(result.sessions), 2)
                self.assertEqual(validate_schedule(request, result.sessions), ())

    def test_an_invalid_hint_is_not_returned_when_cp_sat_runs_out(self) -> None:
        """The fallback hint must pass the validator like any other plan."""
        request, previous = conflicting_replan()
        issues = (Violation(ViolationCode.BUSY, "lab"),)
        with patch("scheduling.solver.validate_schedule", return_value=issues):
            result = solve_schedule(
                request, time_limit_seconds=0, preferred_sessions=previous
            )
        self.assertEqual(result.status, SolveStatus.UNRESOLVED)
        self.assertEqual(result.sessions, ())

    def test_model_building_counts_against_the_time_limit(self) -> None:
        """Time spent before CP-SAT starts is taken out of its wall-clock budget."""
        request, previous = conflicting_replan()
        # Every clock reading is 100 s after the last, so the budget is spent.
        with patch("scheduling.solver.monotonic", side_effect=count(0.0, 100.0)):
            result = solve_schedule(
                request, time_limit_seconds=5, preferred_sessions=previous
            )
        self.assertEqual(result.status, SolveStatus.FEASIBLE)
        self.assertEqual(result.solver_status, "UNKNOWN")

    def test_rejects_invalid_time_limits(self) -> None:
        """Reject negative and non-finite time limits before calling CP-SAT."""
        for time_limit in (-1, float("inf"), float("nan")):
            with self.subTest(time_limit=time_limit), self.assertRaises(ValueError):
                solve_schedule(self.request, time_limit_seconds=time_limit)
            with self.subTest(deterministic=time_limit), self.assertRaises(ValueError):
                solve_schedule(self.request, deterministic_time_limit=time_limit)

    def test_reports_solver_model_errors_separately(self) -> None:
        """Keep a CP-SAT model error separate from the student's infeasibility."""
        request, previous = conflicting_replan()
        with patch.object(
            cp_model.CpSolver, "solve", return_value=cp_model.MODEL_INVALID
        ):
            result = solve_schedule(request, preferred_sessions=previous)
        self.assertEqual(result.status, SolveStatus.SOLVER_ERROR)
        self.assertEqual(result.solver_status, "MODEL_INVALID")
        self.assertEqual(result.sessions, ())

    def test_withholds_sessions_when_validation_fails(self) -> None:
        """Returning an assignment from the solver does not validate that plan."""
        issues = (Violation(ViolationCode.BUSY, "lab"),)
        with patch("scheduling.solver.validate_schedule", return_value=issues):
            result = solve_schedule(self.request)
        self.assertEqual(result.status, SolveStatus.INVALID_PLAN)
        self.assertEqual(result.sessions, ())
        self.assertEqual(result.violations, issues)


class SolverPathTests(unittest.TestCase):
    """Exercise the flow, relabelling, repair and CP-SAT paths explicitly."""

    def test_cp_sat_keeps_the_best_attainable_number_of_blocks(self) -> None:
        """A contradicting prerequisite lets only one old block stay, provably."""
        request, previous = conflicting_replan()
        for deterministic in (None, 5.0):
            with self.subTest(deterministic=deterministic):
                result = solve_schedule(
                    request,
                    preferred_sessions=previous,
                    deterministic_time_limit=deterministic,
                )
                self.assertEqual(result.status, SolveStatus.OPTIMAL)
                self.assertEqual(validate_schedule(request, result.sessions), ())
                kept = set(result.sessions) & set(previous)
                self.assertEqual(len(kept), 1)

    def test_proves_infeasibility_with_the_flow_bound(self) -> None:
        """Deadlines that fit one by one but not together are rejected quickly."""
        request = ScheduleRequest(
            start_date=date(2026, 11, 25),
            timezone="UTC",
            now=instant(14),
            tasks=(Task("a", instant(15), 60), Task("b", instant(15), 30)),
        )
        result = solve_schedule(request)
        self.assertEqual(result.status, SolveStatus.INFEASIBLE)
        self.assertEqual(result.sessions, ())

    def test_prerequisite_tightening_proves_infeasibility(self) -> None:
        """A dependent due early leaves its prerequisite too little room."""
        request = ScheduleRequest(
            start_date=date(2026, 11, 25),
            timezone="UTC",
            now=instant(14),
            tasks=(
                Task("prep", instant(18), 60),
                Task("lab", instant(15), 30, prerequisite_ids=("prep",)),
            ),
        )
        self.assertEqual(solve_schedule(request).status, SolveStatus.INFEASIBLE)

    def test_repair_keeps_old_blocks_when_a_prerequisite_blocks_the_shortcut(
        self,
    ) -> None:
        """Refill a displaced dependent block after its prerequisite, not before."""
        request = ScheduleRequest(
            start_date=date(2026, 11, 25),
            timezone="UTC",
            now=instant(14),
            tasks=(
                Task("prep", instant(18), 30),
                Task("lab", instant(18), 60, prerequisite_ids=("prep",)),
            ),
            busy=(BusyInterval(instant(15, 30), instant(16)),),
        )
        previous = (
            Session("prep", instant(15), instant(15, 30)),
            Session("lab", instant(15, 30), instant(16)),
            Session("lab", instant(16), instant(16, 30)),
        )
        result = solve_schedule(request, preferred_sessions=previous)
        self.assertEqual(result.status, SolveStatus.OPTIMAL)
        self.assertEqual(validate_schedule(request, result.sessions), ())
        self.assertIn(previous[0], result.sessions)
        self.assertIn(previous[2], result.sessions)

    def test_blocks_straddling_local_midnight_use_cp_sat(self) -> None:
        """Without whole-day blocks the flow is inexact, so CP-SAT decides."""
        request = ScheduleRequest(
            start_date=date(2026, 11, 25),
            timezone="UTC",
            now=instant(22),
            tasks=(Task("lab", instant(23, 30), 60),),
            daily_max_minutes=60,
        )
        days = list(request.local_days())
        shifted = [
            (day, start + timedelta(minutes=15), end + timedelta(minutes=15))
            for day, start, end in days
        ]
        with patch.object(
            ScheduleRequest, "local_days", side_effect=lambda: iter(shifted)
        ):
            result = solve_schedule(request)
        self.assertEqual(result.status, SolveStatus.FEASIBLE)
        self.assertEqual(len(result.sessions), 2)

    def test_first_draft_avoids_night_hours_for_a_light_load(self) -> None:
        """Soft quality keeps a light first draft out of 23:00-07:00 local time."""
        zone = "America/New_York"
        base = ScheduleRequest(date(2026, 11, 25), zone, instant(5), ())
        tasks = tuple(
            Task(f"t{index}", base.window_start + timedelta(days=3 + index), 240)
            for index in range(4)
        )
        prerequisites = (
            tasks[0],
            *(replace(task, prerequisite_ids=(tasks[0].id,)) for task in tasks[1:]),
        )
        for chosen in (tasks, prerequisites):
            with self.subTest(prerequisites=chosen is prerequisites):
                request = replace(base, tasks=chosen)
                result = solve_schedule(request)
                self.assertEqual(result.status, SolveStatus.FEASIBLE)
                self.assertEqual(validate_schedule(request, result.sessions), ())
                self.assertFalse(
                    [s for s in result.sessions if is_night(s.start, zone)]
                )

    def test_heavy_days_are_spread_when_deadlines_allow(self) -> None:
        """Work due in a week does not all land on the first day."""
        base = ScheduleRequest(date(2026, 11, 25), "UTC", instant(0), ())
        request = replace(
            base, tasks=(Task("essay", base.window_start + timedelta(days=7), 900),)
        )
        result = solve_schedule(request)
        self.assertEqual(result.status, SolveStatus.FEASIBLE)
        first_day = [s for s in result.sessions if s.start < instant(0) + timedelta(1)]
        self.assertLess(len(first_day), len(result.sessions))


def light_fortnight(*, chained: bool) -> ScheduleRequest:
    """Build 28 hours of work over a New York fortnight, starting at midnight.

    Four-hour days fit easily: ten hours are due by day 4 and six more by day
    5, then six by day 9 and six by day 13, optionally chained in order.
    """
    base = ScheduleRequest(
        date(2026, 11, 25),
        "America/New_York",
        datetime(2026, 11, 25, 5, tzinfo=UTC),
        (),
    )
    start = base.window_start
    return replace(
        base,
        tasks=(
            Task("a", start + timedelta(days=5), 360),
            Task("b", start + timedelta(days=9), 360, ("a",) if chained else ()),
            Task("c", start + timedelta(days=13), 360, ("b",) if chained else ()),
            Task("d", start + timedelta(days=4), 600),
        ),
    )


def daily_hours(
    request: ScheduleRequest, sessions: tuple[Session, ...]
) -> dict[date, float]:
    """Sum scheduled hours per local date."""
    zone = ZoneInfo(request.timezone)
    blocks = Counter(session.start.astimezone(zone).date() for session in sessions)
    return {day: count / 2 for day, count in blocks.items()}


class PlanQualityTests(unittest.TestCase):
    """The soft objective levels daily load without overriding retention."""

    def test_a_light_fortnight_stays_within_four_hours_a_day(self) -> None:
        """Earliness never piles a light workload onto one long first day."""
        for chained in (False, True):
            with self.subTest(chained=chained):
                request = light_fortnight(chained=chained)
                result = solve_schedule(request)
                self.assertIn(
                    result.status, (SolveStatus.FEASIBLE, SolveStatus.OPTIMAL)
                )
                self.assertEqual(validate_schedule(request, result.sessions), ())
                self.assertLessEqual(
                    max(daily_hours(request, result.sessions).values()), 4
                )
                self.assertFalse(
                    [s for s in result.sessions if is_night(s.start, request.timezone)]
                )

    def test_cp_sat_improves_a_poor_first_draft_hint(self) -> None:
        """Without a relabelled flow plan, CP-SAT still levels the greedy hint."""
        request = light_fortnight(chained=True)
        with patch("scheduling.solver._relabel", return_value=None):
            # The wall limit is only a safety net far above the work budget.
            result = solve_schedule(
                request, time_limit_seconds=600, deterministic_time_limit=10
            )
        self.assertEqual(result.status, SolveStatus.FEASIBLE)
        self.assertEqual(validate_schedule(request, result.sessions), ())
        self.assertLessEqual(max(daily_hours(request, result.sessions).values()), 4)

    def test_first_draft_without_a_complete_hint_finds_then_improves(self) -> None:
        """CP-SAT first finds any plan, then levels it, within one budget."""
        request = light_fortnight(chained=True)
        with (
            patch("scheduling.solver._relabel", return_value=None),
            patch("scheduling.solver._greedy_assignment", return_value={}),
        ):
            solved = solve_schedule(request, deterministic_time_limit=10)
            spent = solve_schedule(request, time_limit_seconds=0)
        self.assertEqual(solved.status, SolveStatus.FEASIBLE)
        self.assertEqual(validate_schedule(request, solved.sessions), ())
        self.assertEqual(spent.status, SolveStatus.UNRESOLVED)

    def test_retention_outranks_a_heavy_day(self) -> None:
        """A replan keeps a previous eight-hour day rather than spreading it."""
        base = light_fortnight(chained=False)
        start = base.window_start + timedelta(hours=8)
        request = replace(
            base, tasks=(Task("essay", base.window_start + timedelta(days=7), 480),)
        )
        previous = tuple(
            Session("essay", start + index * BLOCK, start + (index + 1) * BLOCK)
            for index in range(16)
        )
        result = solve_schedule(request, preferred_sessions=previous)
        self.assertEqual(result.status, SolveStatus.OPTIMAL)
        self.assertEqual(result.sessions, previous)


# The real flow class, captured before any test patches the module.
_REAL_FLOW = min_cost_flow.SimpleMinCostFlow


class BudgetLimitTests(unittest.TestCase):
    """A deterministic budget governs a phase; a wall-only one keeps its cap."""

    def test_deterministic_budget_ignores_the_wall_cap(self) -> None:
        """Only the overall deadline bounds wall time beside a work budget."""
        with patch("scheduling.solver.monotonic", return_value=100.0):
            work = solver._Budget(deadline=160.0, deterministic=10.0)
            wall_only = solver._Budget(deadline=160.0, deterministic=None)
            limits = work.limits(1.0, 2.0)
            capped = wall_only.limits(1.0, 2.0)
        self.assertEqual((limits.wall, limits.work), (60.0, 2.0))
        self.assertEqual((capped.wall, capped.work), (1.0, None))


class _BrokenFlow:
    """A min-cost flow that reports a bad cost range and a short maximum flow.

    It wraps and forwards to a real flow, and still runs the real solve so
    OR-Tools never reads unsolved state, but reports what a failed solve
    looks like: a non-OPTIMAL status and no flow carried.
    """

    def __init__(self) -> None:
        """Wrap a real OR-Tools min-cost flow."""
        self._flow = _REAL_FLOW()

    def __getattr__(self, name: str) -> object:
        """Forward everything not overridden to the real flow."""
        return getattr(self._flow, name)

    def solve_max_flow_with_min_cost(self) -> object:
        """Solve, then fail the way OR-Tools does when costs overflow."""
        self._flow.solve_max_flow_with_min_cost()
        return self._flow.BAD_COST_RANGE

    def maximum_flow(self) -> int:
        """Carry nothing, as a failed solve does."""
        return 0


class FlowStatusTests(unittest.TestCase):
    """A flow that did not solve proves nothing; CP-SAT decides instead."""

    def test_a_failed_flow_falls_through_to_cp_sat(self) -> None:
        """A bad flow status is not reported as INFEASIBLE."""
        request = ScheduleRequest(
            start_date=date(2026, 11, 25),
            timezone="America/New_York",
            now=instant(14),
            tasks=(Task("lab", instant(17), 60), Task("essay", instant(18), 90)),
        )
        cp_sat = patch.object(solver, "_solve_cp_sat", wraps=solver._solve_cp_sat)
        with (
            patch.object(min_cost_flow, "SimpleMinCostFlow", _BrokenFlow),
            cp_sat as searched,
        ):
            result = solve_schedule(request)
        searched.assert_called_once()
        self.assertEqual(result.status, SolveStatus.FEASIBLE)
        self.assertEqual(len(result.sessions), 5)
        self.assertEqual(validate_schedule(request, result.sessions), ())
