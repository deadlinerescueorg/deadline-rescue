"""Verify candidate plans independently of the scheduling solver.

A complete plan gives every task exactly its remaining blocks. A triage
(``partial``) plan may give a task fewer, never more; every other hard rule
still applies, and ``task_shortfalls`` lists what it leaves unplanned.

A task due after the window (``ScheduleRequest.head_start_targets``) is a
soft goal in both kinds of plan: any number of blocks up to its target is
valid, more is an ``EFFORT`` violation, and ``head_start_progress`` reports
how much of the target a plan covers. Head starts are never shortfalls.

Rest rules (``ScheduleRequest.rest``) are hard in both kinds of plan: a
session using any minute of rest time is a ``REST`` violation, unless the
student allowed rest time for this one plan (``rest_allowed_once``).
Completed sessions are history, not plan, and are never checked against them.
"""

from collections import Counter, defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo

from .models import (
    BLOCK,
    BLOCK_MINUTES,
    MINUTE,
    SECOND,
    Importance,
    ScheduleRequest,
    Session,
    Task,
    as_utc,
)


class ViolationCode(StrEnum):
    """Constraint that a candidate plan violates."""

    INVALID_SESSION = "invalid_session"
    UNKNOWN_TASK = "unknown_task"
    OUTSIDE_WINDOW = "outside_window"
    PAST = "past"
    TIME_GRID = "time_grid"
    OVERLAP = "overlap"
    BUSY = "busy"
    OUTSIDE_STUDY_WINDOWS = "outside_study_windows"
    REST = "rest"
    DAILY_LIMIT = "daily_limit"
    PREREQUISITE = "prerequisite"
    DEADLINE = "deadline"
    EFFORT = "effort"
    PINNED = "pinned"
    PIN_PLAN = "pin_plan"


@dataclass(frozen=True)
class Violation:
    """One failing constraint and the affected task or local day."""

    code: ViolationCode
    task_id: str | None = None
    day: date | None = None
    prerequisite_id: str | None = None
    session: Session | None = None


@dataclass(frozen=True)
class TaskShortfall:
    """Remaining work a triage plan leaves unplanned for one task.

    ``planned_minutes`` is the planned blocks' time, capped at the remaining
    work (a 45-minute task fills two blocks), so ``missing_minutes`` is zero
    exactly when every required block is planned.
    """

    task_id: str
    importance: Importance
    remaining_minutes: int
    planned_minutes: int
    missing_blocks: int

    @property
    def missing_minutes(self) -> int:
        """Return the remaining minutes the plan does not cover."""
        return self.remaining_minutes - self.planned_minutes


@dataclass(frozen=True)
class HeadStart:
    """How much of a paced task's fair share a plan covers (a soft goal).

    Minutes are capped at the remaining work, as for ``TaskShortfall``.
    """

    task_id: str
    due: datetime
    importance: Importance
    remaining_minutes: int
    target_minutes: int
    planned_minutes: int
    missing_blocks: int


def _normalized(sessions: Sequence[Session], issues: list[Violation]) -> list[Session]:
    """Return positive UTC sessions, recording unreadable ones as issues."""
    normalized: list[Session] = []
    for session in sessions:
        try:
            start, end = as_utc(session.start), as_utc(session.end)
        except (ValueError, OverflowError):
            issues.append(Violation(ViolationCode.INVALID_SESSION, session.task_id))
            continue
        if end <= start:
            issues.append(Violation(ViolationCode.INVALID_SESSION, session.task_id))
            continue
        normalized.append(Session(session.task_id, start, end))
    return normalized


def _planned_blocks(sessions: Sequence[Session]) -> Counter[str]:
    """Count each task's whole 30-minute blocks."""
    return Counter(
        session.task_id for session in sessions if session.end - session.start == BLOCK
    )


def task_shortfalls(
    request: ScheduleRequest, sessions: Sequence[Session]
) -> tuple[TaskShortfall, ...]:
    """List the tasks a plan gives fewer blocks than they need, in task order.

    Unreadable sessions count for nothing here; ``validate_schedule`` reports
    them.
    """
    blocks = _planned_blocks(_normalized(sessions, []))
    paced = request.head_start_targets()
    return tuple(
        TaskShortfall(
            task.id,
            task.importance,
            task.remaining_minutes,
            min(task.remaining_minutes, blocks[task.id] * BLOCK_MINUTES),
            task.required_blocks - blocks[task.id],
        )
        for task in request.tasks
        if task.id not in paced and blocks[task.id] < task.required_blocks
    )


def head_start_progress(
    request: ScheduleRequest, sessions: Sequence[Session]
) -> tuple[HeadStart, ...]:
    """Report each paced task's planned blocks against its target, in task order.

    Unreadable sessions count for nothing here; ``validate_schedule`` reports
    them.
    """
    blocks = _planned_blocks(_normalized(sessions, []))
    targets = request.head_start_targets()
    return tuple(
        HeadStart(
            task.id,
            task.due,
            task.importance,
            task.remaining_minutes,
            min(task.remaining_minutes, targets[task.id] * BLOCK_MINUTES),
            min(task.remaining_minutes, blocks[task.id] * BLOCK_MINUTES),
            max(0, targets[task.id] - blocks[task.id]),
        )
        for task in request.tasks
        if task.id in targets
    )


def weighted_shortfall(request: ScheduleRequest, sessions: Sequence[Session]) -> int:
    """Return the importance-weighted count of unplanned blocks (triage's cost)."""
    weights = {task.id: task.weight for task in request.tasks}
    return sum(
        weights[item.task_id] * item.missing_blocks
        for item in task_shortfalls(request, sessions)
    )


def validate_schedule(
    request: ScheduleRequest,
    sessions: Sequence[Session],
    *,
    partial: bool = False,
    session_details: bool = False,
) -> tuple[Violation, ...]:
    """Return violations found in a candidate plan, or an empty tuple.

    A complete plan (the default) must give every task exactly its remaining
    blocks, except that a paced task (due after the window) may get any
    number up to its head-start target. With ``partial`` (a triage plan) a
    task may get fewer but never more, and a dependent may not start before
    any planned block of its prerequisite ends; all other hard rules are the
    same. With ``session_details``, include the exact block where a violation
    can be traced to one session.
    """
    issues: list[Violation] = []
    normalized = _normalized(sessions, issues)

    tasks = {task.id: task for task in request.tasks}
    longest: Session | None = None
    for session in sorted(normalized, key=lambda candidate: candidate.start):
        if longest is not None and session.start < longest.end:
            issues.append(
                Violation(
                    ViolationCode.OVERLAP,
                    session.task_id,
                    session=session if session_details else None,
                )
            )
            if session_details:
                issues.append(
                    Violation(ViolationCode.OVERLAP, longest.task_id, session=longest)
                )
        if longest is None or session.end > longest.end:
            longest = session
        issues.extend(
            replace(issue, session=session) if session_details else issue
            for issue in _session_violations(
                request, session, tasks.get(session.task_id)
            )
        )

    missing_pins = set(request.pinned_sessions) - set(normalized)
    issues.extend(
        Violation(ViolationCode.PINNED, task_id)
        for task_id in sorted({pin.task_id for pin in missing_pins})
    )
    blocks = _planned_blocks(normalized)
    paced = request.head_start_targets()
    issues.extend(
        Violation(ViolationCode.EFFORT, task.id)
        for task in request.tasks
        if (
            blocks[task.id] > paced[task.id]
            if task.id in paced
            else blocks[task.id] > task.required_blocks
            or (not partial and blocks[task.id] < task.required_blocks)
        )
    )
    issues.extend(_prerequisite_violations(tasks, normalized, blocks, partial=partial))
    issues.extend(_daily_violations(request, normalized))
    return tuple(issues)


def _session_violations(
    request: ScheduleRequest, session: Session, task: Task | None
) -> Iterator[Violation]:
    """Check a positive, UTC-normalized interval against the fixed inputs."""
    task_id = session.task_id
    if session.start < request.window_start or session.end > request.window_end:
        yield Violation(ViolationCode.OUTSIDE_WINDOW, task_id)
    if session.start < request.now:
        yield Violation(ViolationCode.PAST, task_id)
    if (
        session.end - session.start != BLOCK
        or (session.start - request.window_start) % BLOCK != timedelta()
    ):
        yield Violation(ViolationCode.TIME_GRID, task_id)
    if any(
        session.start < busy.end and busy.start < session.end for busy in request.busy
    ):
        yield Violation(ViolationCode.BUSY, task_id)
    windows = request.study_windows
    if windows is not None and not any(
        window.start <= session.start and session.end <= window.end
        for window in windows
    ):
        yield Violation(ViolationCode.OUTSIDE_STUDY_WINDOWS, task_id)
    if (day := _rest_day(request, session)) is not None:
        yield Violation(ViolationCode.REST, task_id, day=day)
    if task is None:
        yield Violation(ViolationCode.UNKNOWN_TASK, task_id)
    elif session.end > task.due:
        yield Violation(ViolationCode.DEADLINE, task_id)


def _rest_day(request: ScheduleRequest, session: Session) -> date | None:
    """Return the local date of the first rest-time minute a session uses.

    Unlike the solver, which classifies whole free blocks, this walks every
    whole minute of the session in the plan's time zone and asks the rules
    about each one, so a session of any length or alignment is judged by the
    wall clock alone. Rest allowed once (or no rules) accepts any time. Only
    the part inside the planning window is walked; time outside it is an
    ``OUTSIDE_WINDOW`` violation already.
    """
    rest = request.rest
    if request.rest_allowed_once or rest.is_empty:
        return None
    zone = ZoneInfo(request.timezone)
    moment = max(session.start, request.window_start)
    end = min(session.end, request.window_end)
    while moment < end:
        local = moment.astimezone(zone)
        if rest.rule_at(local) is not None:
            return local.date()
        # On to the next whole minute, where the next rule boundary could be.
        moment = moment.replace(second=0, microsecond=0) + MINUTE
    return None


def _daily_violations(
    request: ScheduleRequest, sessions: Sequence[Session]
) -> Iterator[Violation]:
    """Check elapsed future work against what remains of each daily limit."""
    for day, start, end, limit in request.daily_capacity():
        seconds = sum(
            max(0, (min(end, session.end) - max(start, session.start)) // SECOND)
            for session in sessions
        )
        if seconds > limit:
            yield Violation(ViolationCode.DAILY_LIMIT, day=day)


def _prerequisite_violations(
    tasks: dict[str, Task],
    sessions: Sequence[Session],
    blocks: Counter[str],
    *,
    partial: bool,
) -> Iterator[Violation]:
    """Verify prerequisite work before the first dependent session.

    A complete plan needs all of the prerequisite's remaining work first; a
    partial plan needs whatever of it is planned to end first.
    """
    by_task: dict[str, list[Session]] = defaultdict(list)
    for session in sessions:
        by_task[session.task_id].append(session)
    for task in tasks.values():
        if not task.prerequisite_ids or task.id not in by_task:
            continue
        first_start = min(session.start for session in by_task[task.id])
        for prerequisite_id in task.prerequisite_ids:
            required = tasks[prerequisite_id].required_blocks
            if required == 0:
                continue
            incomplete = not partial and blocks[prerequisite_id] < required
            if incomplete or any(
                session.end > first_start for session in by_task[prerequisite_id]
            ):
                yield Violation(
                    ViolationCode.PREREQUISITE, task.id, prerequisite_id=prerequisite_id
                )
