"""Scheduling inputs and work sessions, independent of storage and OR-Tools."""

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from functools import cache
from graphlib import CycleError, TopologicalSorter
from itertools import pairwise
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

WINDOW_DAYS = 14
BLOCK_MINUTES = 30
BLOCK = timedelta(minutes=BLOCK_MINUTES)
SECOND = timedelta(seconds=1)
SECONDS_PER_MINUTE = 60
# Names zoneinfo can load that are not IANA zones a student can plan in.
_PSEUDO_ZONES = frozenset({"localtime", "Factory", "posixrules"})


@cache
def supported_timezones() -> frozenset[str]:
    """Return the IANA zone names accepted for planning (computed once)."""
    return frozenset(available_timezones()) - _PSEUDO_ZONES


def as_utc(value: datetime) -> datetime:
    """Convert a real, timezone-aware instant to UTC."""
    zone = value.tzinfo
    if zone is None or value.utcoffset() is None:
        raise ValueError("A timezone-aware timestamp is required.")
    utc = value.astimezone(UTC)
    if utc.astimezone(zone).replace(tzinfo=None) != value.replace(tzinfo=None):
        raise ValueError("The timestamp falls in a skipped local clock hour.")
    return utc


@dataclass(frozen=True)
class TimeInterval:
    """A nonempty half-open UTC interval."""

    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        """Normalize both instants and reject empty or reversed intervals."""
        start, end = as_utc(self.start), as_utc(self.end)
        if end <= start:
            raise ValueError("An interval must end after it starts.")
        object.__setattr__(self, "start", start)
        object.__setattr__(self, "end", end)


@dataclass(frozen=True)
class BusyInterval(TimeInterval):
    """An interval occupied by a fixed commitment."""


def _merge_windows(windows: tuple[TimeInterval, ...]) -> tuple[TimeInterval, ...]:
    """Combine overlapping or adjacent study windows."""
    merged: list[TimeInterval] = []
    for window in sorted(windows, key=lambda window: window.start):
        if merged and window.start <= merged[-1].end:
            previous = merged[-1]
            merged[-1] = TimeInterval(previous.start, max(previous.end, window.end))
        else:
            merged.append(window)
    return tuple(merged)


class Importance(StrEnum):
    """How much an assignment matters when not all of the work can fit.

    It is the intake task's ``priority``. Complete plans ignore it; a triage
    plan (see ``solver.solve_schedule``) leaves the least important work
    unplanned first.
    """

    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"


# Cost of leaving one 30-minute block of a task unplanned in a triage plan.
# Each level weighs three times the one below, so one high block counts as
# much as three normal blocks, and one normal block as much as three low ones.
IMPORTANCE_WEIGHTS: Mapping[Importance, int] = {
    Importance.LOW: 1,
    Importance.NORMAL: 3,
    Importance.HIGH: 9,
}


class TaskKind(StrEnum):
    """What a task is: ordinary work, or an exam or quiz to review for.

    It is the intake task's ``kind``. An exam's study time is spread over
    several days before it as spaced review (see ``scheduling.spacing``);
    any other task is planned as early as the rules allow.
    """

    ASSIGNMENT = "assignment"
    EXAM = "exam"


@dataclass(frozen=True)
class Task:
    """An in-scope confirmed task with its remaining study time in minutes.

    ``importance`` only matters for triage plans and ``kind`` only for how an
    exam's review is spread; both have defaults so snapshots saved before
    they existed still decode.
    """

    id: str
    due: datetime
    remaining_minutes: int
    prerequisite_ids: tuple[str, ...] = ()
    importance: Importance = Importance.NORMAL
    kind: TaskKind = TaskKind.ASSIGNMENT

    def __post_init__(self) -> None:
        """Validate the task identifier, effort, deadline, importance and kind."""
        if not self.id.strip():
            raise ValueError("A task identifier is required.")
        if self.remaining_minutes < 0:
            raise ValueError("Remaining minutes cannot be negative.")
        object.__setattr__(self, "due", as_utc(self.due))
        try:
            object.__setattr__(self, "importance", Importance(self.importance))
        except ValueError as exc:
            raise ValueError("Importance must be low, normal or high.") from exc
        try:
            object.__setattr__(self, "kind", TaskKind(self.kind))
        except ValueError as exc:
            raise ValueError("Kind must be assignment or exam.") from exc

    @property
    def is_exam(self) -> bool:
        """Report whether this task is an exam or quiz (spaced review)."""
        return self.kind is TaskKind.EXAM

    @property
    def required_blocks(self) -> int:
        """Return the remaining effort rounded up to whole 30-minute blocks."""
        return (self.remaining_minutes + BLOCK_MINUTES - 1) // BLOCK_MINUTES

    @property
    def weight(self) -> int:
        """Return the triage cost of leaving one of this task's blocks unplanned."""
        return IMPORTANCE_WEIGHTS[self.importance]


def _validate_task_graph(tasks: tuple[Task, ...]) -> None:
    """Require unique task IDs, known dependencies and an acyclic graph."""
    prerequisites = {task.id: task.prerequisite_ids for task in tasks}
    if len(prerequisites) != len(tasks):
        raise ValueError("Task identifiers must be unique.")
    for task_id, ids in prerequisites.items():
        if len(set(ids)) != len(ids):
            raise ValueError(f"Prerequisite IDs for task {task_id} must be unique.")
        for prerequisite_id in ids:
            if prerequisite_id not in prerequisites:
                raise ValueError(f"Unknown prerequisite task: {prerequisite_id}.")
    try:
        TopologicalSorter(prerequisites).prepare()
    except CycleError as exc:
        raise ValueError("Task prerequisites must not contain a cycle.") from exc


@dataclass(frozen=True)
class Session:
    """One work block whose values will be checked against its role in a plan."""

    task_id: str
    start: datetime
    end: datetime


def normalize_future_sessions(
    sessions: Iterable[Session], now: datetime
) -> frozenset[Session]:
    """Return unique previous blocks starting at or after the cutoff, in UTC."""
    future: set[Session] = set()
    for session in sessions:
        start, end = as_utc(session.start), as_utc(session.end)
        if end - start != BLOCK:
            raise ValueError("A previous session must be a 30-minute block.")
        if start >= now:
            future.add(Session(session.task_id, start, end))
    return frozenset(future)


def _completed_intervals(
    sessions: tuple[Session, ...], now: datetime
) -> tuple[TimeInterval, ...]:
    """Normalize recorded blocks from this or an earlier planning window."""
    intervals: list[TimeInterval] = []
    for session in sessions:
        interval = TimeInterval(session.start, session.end)
        if not session.task_id.strip():
            raise ValueError("A completed session must identify a task.")
        if interval.end - interval.start != BLOCK or interval.end > now:
            raise ValueError("A completed session must be a past 30-minute block.")
        intervals.append(interval)
    intervals.sort(key=lambda interval: interval.start)
    if any(later.start < earlier.end for earlier, later in pairwise(intervals)):
        raise ValueError("Completed sessions cannot overlap.")
    return tuple(intervals)


@dataclass(frozen=True)
class LoggedWork:
    """Study minutes logged on one local day without exact session times.

    Intake work entries record how long the student worked and when they
    logged it, not when the work happened, so the time counts against the
    logging day's daily limit instead of becoming a completed session.
    """

    day: date
    minutes: int

    def __post_init__(self) -> None:
        """Require a nonnegative whole number of minutes."""
        if (
            not isinstance(self.minutes, int)
            or isinstance(self.minutes, bool)
            or self.minutes < 0
        ):
            raise ValueError("Logged minutes must be a nonnegative integer.")


class RestRule(StrEnum):
    """Which rest rule keeps a moment free of study (see ``RestRules``)."""

    DAY_OFF = "day_off"
    MEAL = "meal"
    NO_STUDY_AFTER = "no_study_after"
    NO_STUDY_BEFORE = "no_study_before"


MAX_MEALS = 3
DAYS_PER_WEEK = 7
MINUTE = timedelta(minutes=1)


def _on_the_half_hour(value: time) -> bool:
    """Report whether a naive wall-clock time falls on :00 or :30 exactly."""
    return value.tzinfo is None and not (
        value.minute % BLOCK_MINUTES or value.second or value.microsecond
    )


@dataclass(frozen=True)
class MealWindow:
    """A protected local wall-clock window, ``[start, end)`` on every day.

    Both ends fall on the hour or half hour and the window stays within one
    day (it cannot wrap past midnight).
    """

    start: time
    end: time

    def __post_init__(self) -> None:
        """Require tidy, ordered, naive wall-clock times."""
        if not (_on_the_half_hour(self.start) and _on_the_half_hour(self.end)):
            raise ValueError("Meal times start and end on the hour or half hour.")
        if self.end <= self.start:
            raise ValueError("A meal time must end after it starts, on the same day.")

    def covers(self, wall: time) -> bool:
        """Report whether a local wall-clock time falls inside the window."""
        return self.start <= wall < self.end


@dataclass(frozen=True)
class RestRules:
    """Rest the student protects: hard rules every plan keeps.

    * ``days_off``: local weekdays (``date.weekday()``, Monday is 0) with no
      study at all. At least one day a week stays open.
    * ``meals``: up to three protected local windows, kept free every day.
    * ``no_study_after``: the latest a block may end, on every local day.
    * ``no_study_before``: the earliest a block may start, on every local day.

    All times are naive local wall-clock times on the hour or half hour and
    are read in the plan's time zone, moment by moment, so they keep their
    meaning across daylight-saving changes: a 1-2 AM meal covers both 1 AM
    hours on a fall-back night and nothing on a spring-forward one. The
    latest time cannot be midnight and must follow the earliest. Days and
    meals are stored sorted, so equal rules compare equal.
    """

    days_off: tuple[int, ...] = ()
    meals: tuple[MealWindow, ...] = ()
    no_study_after: time | None = None
    no_study_before: time | None = None

    def __post_init__(self) -> None:
        """Validate and normalize the rules."""
        if any(
            not isinstance(day, int)
            or isinstance(day, bool)
            or not 0 <= day < DAYS_PER_WEEK
            for day in self.days_off
        ):
            raise ValueError("Days off are weekdays from Monday (0) to Sunday (6).")
        days = tuple(sorted(set(self.days_off)))
        if len(days) == DAYS_PER_WEEK:
            raise ValueError("Keep at least one day a week open for study.")
        if len(self.meals) > MAX_MEALS:
            raise ValueError(f"Protect at most {MAX_MEALS} meal times.")
        meals = tuple(sorted(self.meals, key=lambda meal: meal.start))
        if any(later.start < earlier.end for earlier, later in pairwise(meals)):
            raise ValueError("Meal times cannot overlap.")
        for value in (self.no_study_after, self.no_study_before):
            if value is not None and not _on_the_half_hour(value):
                raise ValueError("Study times start on the hour or half hour.")
        if self.no_study_after == time.min:
            raise ValueError("The latest study time must be after midnight.")
        if self.no_study_before == time.min:
            raise ValueError("The earliest study time must be after midnight.")
        if (
            self.no_study_after is not None
            and self.no_study_before is not None
            and self.no_study_before >= self.no_study_after
        ):
            raise ValueError("The earliest study time must come before the latest.")
        object.__setattr__(self, "days_off", days)
        object.__setattr__(self, "meals", meals)

    @property
    def is_empty(self) -> bool:
        """Report whether no rest rule is set."""
        return (
            not self.days_off
            and not self.meals
            and self.no_study_after is None
            and self.no_study_before is None
        )

    def rule_at(self, moment: datetime) -> RestRule | None:
        """Name the rule that keeps this local moment free, or None.

        ``moment`` is an aware datetime already in the plan's time zone. When
        several rules apply, the day off wins, then meals, then the latest
        and the earliest study times.
        """
        if moment.weekday() in self.days_off:
            return RestRule.DAY_OFF
        wall = moment.time()
        if any(meal.covers(wall) for meal in self.meals):
            return RestRule.MEAL
        if self.no_study_after is not None and wall >= self.no_study_after:
            return RestRule.NO_STUDY_AFTER
        if self.no_study_before is not None and wall < self.no_study_before:
            return RestRule.NO_STUDY_BEFORE
        return None

    def rule_during(
        self, start: datetime, end: datetime, zone: ZoneInfo
    ) -> RestRule | None:
        """Name the first rule any moment of the UTC interval falls under."""
        found = self.first_rest(start, end, zone)
        return None if found is None else found[0]

    def first_rest(
        self, start: datetime, end: datetime, zone: ZoneInfo
    ) -> tuple[RestRule, datetime] | None:
        """Return the first rest moment of a UTC interval (local) and its rule.

        Every rule boundary is on a whole local minute and modern UTC offsets
        are whole minutes, so checking ``start`` and each whole minute after
        it is exact. A half-hour block that starts on a local half hour with one
        UTC offset throughout spans a single rule-free or rule-bound stretch
        of wall time, so its first minute decides it.
        """
        if self.is_empty:
            return None
        first = start.astimezone(zone)
        last = (end - MINUTE).astimezone(zone)
        if (
            end - start == BLOCK
            and first.utcoffset() == last.utcoffset()
            and _on_the_half_hour(first.time())
        ):
            rule = self.rule_at(first)
            return None if rule is None else (rule, first)
        moment = start
        while moment < end:
            local = moment.astimezone(zone)
            if (rule := self.rule_at(local)) is not None:
                return rule, local
            moment = moment.replace(second=0, microsecond=0) + MINUTE
        return None


@dataclass(frozen=True)
class ScheduleRequest:
    """Confirmed hard inputs for the 14 local days beginning on start_date.

    Tasks due inside the window must fit in it. A task due after the window
    gets a soft head-start target instead (see ``head_start_targets``).
    Study windows are absolute intervals. None allows any unoccupied time and
    an empty tuple allows no study time. An absent daily limit is unrestricted.
    Prerequisites refer to tasks in this request. Zero remaining minutes mark
    work that is already complete. Completed sessions and logged work count
    against the daily budget of their local day. Tasks carry remaining effort
    after recorded progress.

    ``rest`` holds the student's rest rules (days off, meal times, earliest
    and latest study times), hard rules like busy time: no free block falls
    in rest time and the validator rejects a plan that uses it. With
    ``rest_allowed_once`` (the student's "allow this once") rest blocks are
    free again for this one plan, but the solver makes each one cost more
    than any other block, and the validator accepts them.
    """

    start_date: date
    timezone: str
    now: datetime
    tasks: tuple[Task, ...]
    busy: tuple[BusyInterval, ...] = ()
    study_windows: tuple[TimeInterval, ...] | None = None
    daily_max_minutes: int | None = None
    completed_sessions: tuple[Session, ...] = ()
    logged_work: tuple[LoggedWork, ...] = ()
    rest: RestRules = field(default_factory=RestRules)
    rest_allowed_once: bool = False
    pinned_sessions: tuple[Session, ...] = ()
    window_start: datetime = field(init=False)
    window_end: datetime = field(init=False)
    _day_boundaries: tuple[datetime, ...] = field(init=False, repr=False)
    _completed_work: tuple[TimeInterval, ...] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        """Resolve local day boundaries, study windows and daily capacity."""
        unsupported = "Choose a supported planning date and IANA time zone."
        if self.timezone not in supported_timezones():
            raise ValueError(unsupported)
        try:
            zone = ZoneInfo(self.timezone)
            boundaries = tuple(
                datetime.combine(
                    self.start_date + timedelta(days=offset), time.min, zone
                ).astimezone(UTC)
                for offset in range(WINDOW_DAYS + 1)
            )
        except (ZoneInfoNotFoundError, OSError, OverflowError, ValueError) as exc:
            raise ValueError(unsupported) from exc
        _validate_task_graph(self.tasks)
        limit = self.daily_max_minutes
        if limit is not None and (
            not isinstance(limit, int) or isinstance(limit, bool) or limit < 0
        ):
            raise ValueError("The daily study limit must be a nonnegative integer.")
        if self.study_windows is not None:
            object.__setattr__(
                self, "study_windows", _merge_windows(self.study_windows)
            )
        now = as_utc(self.now)
        object.__setattr__(self, "now", now)
        object.__setattr__(
            self, "_completed_work", _completed_intervals(self.completed_sessions, now)
        )
        object.__setattr__(self, "window_start", boundaries[0])
        object.__setattr__(self, "window_end", boundaries[-1])
        object.__setattr__(self, "_day_boundaries", boundaries)

    def with_pins(self, pins: Iterable[Session]) -> "ScheduleRequest":
        """Expand stored runs into the future half-hours in this planning window."""
        active = set()
        for pin in pins:
            start = pin.start
            while start + BLOCK <= min(pin.end, self.window_end):
                if start >= max(self.now, self.window_start):
                    active.add(Session(pin.task_id, start, start + BLOCK))
                start += BLOCK
        return replace(
            self,
            pinned_sessions=tuple(
                sorted(active, key=lambda session: (session.start, session.task_id))
            ),
        )

    def free_block_starts(self) -> tuple[datetime, ...]:
        """Return the starts of every whole free 30-minute block, in order.

        A free block starts no earlier than ``now``, lies inside the planning
        window and a study window (when there are any), overlaps no busy
        interval and, unless rest is allowed once, no rest time. The solver
        plans in exactly these blocks and the infeasibility explanation
        counts them.
        """
        open_starts = self._open_block_starts()
        if self.rest_allowed_once or self.rest.is_empty:
            return open_starts
        return tuple(start for start in open_starts if not self.rest_rule_for(start))

    def rest_block_starts(self) -> tuple[tuple[datetime, RestRule], ...]:
        """Return the blocks only rest keeps free, each with the rule, in order.

        These are the blocks "allow this once" would open up: future, inside
        the window and study windows, clear of busy time, but in rest time.
        """
        if self.rest.is_empty:
            return ()
        return tuple(
            (start, rule)
            for start in self._open_block_starts()
            if (rule := self.rest_rule_for(start)) is not None
        )

    def rest_rule_for(self, start: datetime) -> RestRule | None:
        """Name the rest rule covering the block starting at ``start``, if any."""
        return self.rest.rule_during(start, start + BLOCK, ZoneInfo(self.timezone))

    def _open_block_starts(self) -> tuple[datetime, ...]:
        """Return free block starts before rest rules are applied."""
        windows = self.study_windows
        free: list[datetime] = []
        start = self.window_start
        while (end := start + BLOCK) <= self.window_end:
            if (
                start >= self.now
                and all(end <= busy.start or busy.end <= start for busy in self.busy)
                and (
                    windows is None
                    or any(
                        window.start <= start and end <= window.end
                        for window in windows
                    )
                )
            ):
                free.append(start)
            start = end
        return tuple(free)

    def head_start_targets(self) -> dict[str, int]:
        """Return each paced task's head-start target in whole blocks.

        A task is paced when it has remaining work, is due after the
        window's end and has no prerequisite links (a linked task keeps the
        rule that all of its work fits in the window). Its target is its fair
        share of the remaining blocks: the planning window's share of the time
        from the start of planning (``now``, or the window start if later)
        until the deadline, rounded up so even far-off work gets at least one
        block (zero only once the window is over). The target is a soft goal:
        the solver plans up to it where daytime room allows and never more,
        and the validator accepts fewer.
        """
        linked = {
            prerequisite_id
            for task in self.tasks
            for prerequisite_id in task.prerequisite_ids
        } | {task.id for task in self.tasks if task.prerequisite_ids}
        origin = max(self.now, self.window_start)
        window = max(0, (self.window_end - origin) // SECOND)
        targets: dict[str, int] = {}
        for task in self.tasks:
            if (
                not task.required_blocks
                or task.due <= self.window_end
                or task.id in linked
            ):
                continue
            until_due = (task.due - origin) // SECOND
            # Ceiling division keeps the arithmetic exact on whole seconds; a
            # window already over (``now`` past its end) shares nothing.
            targets[task.id] = (
                -(-task.required_blocks * window // until_due) if window else 0
            )
        return targets

    def local_days(self) -> Iterator[tuple[date, datetime, datetime]]:
        """Yield each local date and its corresponding UTC start and end."""
        for offset, (start, end) in enumerate(pairwise(self._day_boundaries)):
            yield self.start_date + timedelta(days=offset), start, end

    def daily_capacity(self) -> Iterator[tuple[date, datetime, datetime, int]]:
        """Yield each bounded local day and its remaining capacity in seconds."""
        if self.daily_max_minutes is None:
            return
        limit = self.daily_max_minutes * SECONDS_PER_MINUTE
        logged: dict[date, int] = {}
        for entry in self.logged_work:
            logged[entry.day] = logged.get(entry.day, 0) + entry.minutes
        for day, start, end in self.local_days():
            spent = sum(
                max(0, (min(end, record.end) - max(start, record.start)) // SECOND)
                for record in self._completed_work
            )
            spent += logged.get(day, 0) * SECONDS_PER_MINUTE
            yield day, start, end, max(0, limit - spent)
