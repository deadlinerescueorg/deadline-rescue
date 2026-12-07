"""Deterministic explanations of solver outcomes and replanning changes.

Neither the model nor the UI is trusted to explain why a plan is infeasible or
why a block moved. These functions derive those explanations from the request
itself, so the student sees reasons the solver's inputs actually support. The
scheduling API returns them as ``SchedulePreview.explanation`` and the agent
reuses them through ``agent.explain``.

Every sentence comes from the ``scheduling.texts_explain`` catalog, and every
public function takes a keyword ``lang`` (English by default, which keeps the
original wording byte for byte). The API passes the request's language, so a
student who reads the app in Spanish gets the same facts in Spanish; the
agent's tools keep English, since their text goes to the model.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from functools import lru_cache
from zoneinfo import ZoneInfo

from .checkins import session_blocks
from .language import Lang
from .models import (
    BLOCK,
    BLOCK_MINUTES,
    MINUTE,
    Importance,
    MealWindow,
    RestRule,
    RestRules,
    ScheduleRequest,
    Session,
    Task,
)
from .replan import MovedSession, PlanDiff
from .solver import SolveResult, SolveStatus, is_night, solve_schedule
from .spacing import MIN_REVIEW_DAYS, exam_spacing
from .texts_explain import EXPLAIN
from .validation import TaskShortfall, head_start_progress
from .wording import (
    WEEKDAYS_EN,
    WEEKDAYS_PLURAL_ES,
    at_clock,
    clock,
    day_label,
    join_and,
    join_es,
    short_date,
    short_weekday,
    weekday_name,
)

# Wall-clock cap on the solve that confirms rest allowed once would fit work
# with prerequisite links before the plan offers it (see _fits_with_rest).
REST_CHECK_SECONDS = 2.0


def status_text(status: SolveStatus, *, lang: Lang = "en") -> str:
    """Say what a solver outcome means for the student, in ``lang``."""
    return EXPLAIN.text(lang, f"status_{status.value}")


# The English status lines, as the agent's tools and older callers read them.
STATUS_TEXT: dict[SolveStatus, str] = {
    status: status_text(status) for status in SolveStatus
}


def _t(lang: Lang, key: str, **fields: object) -> str:
    """Shorthand for an explanation template in ``lang``."""
    return EXPLAIN.text(lang, key, **fields)


@dataclass(frozen=True)
class Shortfall:
    """Work due by ``due`` that exceeds the study time available before it."""

    due: datetime
    required_minutes: int
    available_minutes: int
    task_ids: tuple[str, ...]


HALF_DAY = 12  # Hours on a 12-hour clock face.


def local_label(value: datetime, timezone: str, *, lang: Lang = "en") -> str:
    """Format an instant as a local label such as ``Wed, Nov 25, 9:30 AM``.

    In Spanish: ``mié 25 nov, 09:30``.
    """
    local = value.astimezone(ZoneInfo(timezone))
    return f"{local_day(local, lang=lang)}, {_clock(local, lang=lang)}"


def local_day(value: datetime, *, lang: Lang = "en") -> str:
    """Format a local date as ``Wed, Nov 25`` (no zero padding, as the UI shows)."""
    return day_label(lang, value)


def _clock(value: datetime, *, meridiem: bool = True, lang: Lang = "en") -> str:
    """Format a local time as ``9:30 AM`` (``9:30`` when ``meridiem`` is off).

    Spanish is 24-hour (``09:30``), so it has no meridiem to drop.
    """
    if meridiem or lang == "es":
        return clock(lang, value)
    return f"{value.hour % HALF_DAY or HALF_DAY}:{value.minute:02d}"


def _is_am(value: datetime) -> bool:
    """Whether a local time falls before noon."""
    return value.hour < HALF_DAY


def _max_blocks(
    starts: Sequence[datetime],
    days: Sequence[tuple[datetime, datetime]],
    limits: Mapping[datetime, int],
) -> int:
    """Most free blocks that fit the daily limits, charged by local-day overlap.

    Validation charges each block the seconds it overlaps every local day, so a
    block that straddles local midnight (after a UTC-offset change) spends part
    of two days' limits. Blocks within one day are interchangeable, so only
    whether each boundary-crossing block is taken matters; a dynamic program
    over days settles that exactly. Blocks outside every bounded day and days
    without a limit are uncapped.
    """
    inside = [0] * len(days)
    # Per day: (seconds on that day, seconds on the next day) of its crossing block.
    crossing: dict[int, tuple[int, int]] = {}
    uncapped = 0
    for start in starts:
        end = start + BLOCK
        index = next(
            (i for i, (begin, stop) in enumerate(days) if begin <= start < stop), None
        )
        if index is None:
            uncapped += 1
        elif end <= days[index][1]:
            inside[index] += 1
        else:
            first = int((days[index][1] - start).total_seconds())
            crossing[index] = (first, int(BLOCK.total_seconds()) - first)
    block_seconds = int(BLOCK.total_seconds())
    # best[carried]: most blocks so far when ``carried`` seconds of the previous
    # day's crossing block land on this day (None means it was not taken).
    best: dict[int, int] = {0: 0}
    for index, (begin, _) in enumerate(days):
        limit = limits.get(begin)
        following: dict[int, int] = {}
        for carried, total in best.items():
            for take in (False, True) if index in crossing else (False,):
                spent = carried + (crossing[index][0] if take else 0)
                if limit is None:
                    room = inside[index]
                elif spent > limit:
                    continue
                else:
                    room = min(inside[index], (limit - spent) // block_seconds)
                nxt = crossing[index][1] if take else 0
                following[nxt] = max(following.get(nxt, -1), total + room + take)
        best = following
    return uncapped + max(best.values(), default=0)


def capacity_shortfalls(request: ScheduleRequest) -> list[Shortfall]:
    """Find deadlines whose cumulative work exceeds the free time before them.

    Each check is a capacity certificate: no schedule can place more work
    before a deadline than there are free blocks, after daily limits, ending by
    that deadline. An empty result means the conflict comes from combined
    constraints such as prerequisites rather than raw capacity.
    """
    free = request.free_block_starts()
    limits = {day_start: limit for _, day_start, _, limit in request.daily_capacity()}
    days = [(begin, end) for _, begin, end in request.local_days()]
    # Head starts (work due after the window) are never required, so they
    # cannot make a plan infeasible.
    paced = request.head_start_targets()
    pending = sorted(
        (
            task
            for task in request.tasks
            if task.required_blocks and task.id not in paced
        ),
        key=lambda task: task.due,
    )
    shortfalls: list[Shortfall] = []
    for due in sorted({task.due for task in pending}):
        due_tasks = [task for task in pending if task.due <= due]
        required = sum(task.required_blocks for task in due_tasks)
        available = _max_blocks(
            [start for start in free if start + BLOCK <= due], days, limits
        )
        if required > available:
            shortfalls.append(
                Shortfall(
                    due,
                    required * BLOCK_MINUTES,
                    available * BLOCK_MINUTES,
                    tuple(task.id for task in due_tasks),
                )
            )
    return shortfalls


def _rest_kept(request: ScheduleRequest) -> bool:
    """Report whether rest rules are set and hard for this request."""
    return not request.rest.is_empty and not request.rest_allowed_once


def _opened(request: ScheduleRequest) -> list[Shortfall] | None:
    """Capacity shortfalls if rest time were allowed once, or None.

    None when no rest rule is kept (nothing to open). Counted like
    ``capacity_shortfalls``, daily limits included.
    """
    if not _rest_kept(request):
        return None
    return capacity_shortfalls(replace(request, rest_allowed_once=True))


def _rest_gain(item: Shortfall, opened: Sequence[Shortfall] | None) -> int:
    """Minutes more a short deadline would have with rest allowed once."""
    if opened is None:
        return 0
    available = next(
        (other.available_minutes for other in opened if other.due == item.due),
        # No longer short at that deadline: everything it needs is free.
        item.required_minutes,
    )
    return max(0, available - item.available_minutes)


@lru_cache(maxsize=8)
def _fits_with_rest(request: ScheduleRequest) -> bool:
    """Report whether the request would have a complete plan with rest allowed.

    Without prerequisite links among required work the capacity count is
    exact: each task may use any free block before its deadline, so the
    work fits exactly when no deadline is over capacity, daily limits
    included. With links it is only necessary (a dependent may have to wait
    past its own deadline), so a short solve must find a plan; a solve that
    runs out of time counts as no. Cached, since the offer and the message
    ask about the same request.
    """
    opened = replace(request, rest_allowed_once=True)
    if capacity_shortfalls(opened):
        return False
    paced = request.head_start_targets()
    if not any(
        task.prerequisite_ids
        for task in request.tasks
        if task.required_blocks and task.id not in paced
    ):
        return True
    check = solve_schedule(opened, time_limit_seconds=REST_CHECK_SECONDS)
    return check.status in (SolveStatus.FEASIBLE, SolveStatus.OPTIMAL)


def rest_conflict(request: ScheduleRequest, result: SolveResult) -> bool:
    """Report whether allowing rest time once would help an unfit plan.

    Only certificates count, so the offer is never empty: an infeasible
    request qualifies when its rest rules make some deadline over capacity
    and it would have a complete plan with rest allowed once
    (``_fits_with_rest``); a triage plan qualifies when rest allowed once
    adds free time before a deadline that is over capacity. Without a
    capacity certificate it is False, because rest time might not help.
    """
    if result.status not in (SolveStatus.INFEASIBLE, SolveStatus.TRIAGE):
        return False
    opened = _opened(request)
    shortfalls = capacity_shortfalls(request) if opened is not None else []
    if not shortfalls or opened is None:
        return False
    if result.status is SolveStatus.INFEASIBLE:
        return _fits_with_rest(request)
    return any(_rest_gain(item, opened) for item in shortfalls)


def _combined_rules(request: ScheduleRequest, lang: Lang) -> str:
    """Name the rules that combine to limit a plan, rest time when it binds."""
    if _rest_kept(request) and request.rest_block_starts():
        return _t(lang, "rules_rest")
    return _t(lang, "rules_plain")


def explain_infeasible(
    request: ScheduleRequest, titles: Mapping[str, str], *, lang: Lang = "en"
) -> str:
    """Explain a proven infeasible request in terms of capacity, when possible.

    When rest rules are what keeps the time short (the work would have a
    complete plan with rest allowed once), the message says so, names the
    rules, says how much rest time the first short deadline needs, and
    offers "just this once" or the Rest settings. When rest is only part of
    the shortage it says how much time the rules keep free, and promises
    nothing.
    """
    shortfalls = capacity_shortfalls(request)
    if not shortfalls:
        return _t(lang, "infeasible_combined", rules=_combined_rules(request, lang))
    first = shortfalls[0]
    names = ", ".join(
        titles.get(task_id, _t(lang, "an_assignment")) for task_id in first.task_ids
    )
    missing = first.required_minutes - first.available_minutes
    facts = {
        "due": local_label(first.due, request.timezone, lang=lang),
        "names": names,
        "required": duration_words(first.required_minutes, lang=lang),
        "available": duration_words(first.available_minutes, lang=lang),
        "missing": duration_words(missing, lang=lang),
    }
    opened = _opened(request)
    if opened is not None and _fits_with_rest(request):
        return _t(
            lang,
            "infeasible_rest_fits",
            rest=rest_summary(request.rest, lang=lang),
            **facts,
        )
    text = _t(lang, "infeasible_short", **facts)
    if gain := _rest_gain(first, opened):
        text += _t(
            lang,
            "infeasible_rest_gain",
            rest=rest_summary(request.rest, lang=lang),
            gain=duration_words(gain, lang=lang),
        )
    return text


def duration_words(minutes: int, *, lang: Lang = "en") -> str:
    """Format minutes in words: ``17 hours``, ``2 hours 30 minutes``, ``45 minutes``.

    In Spanish: ``17 horas``, ``2 horas y 30 minutos``, ``45 minutos``.
    """
    hours, rest = divmod(minutes, 60)
    hours_text = _t(lang, "hours_one" if hours == 1 else "hours_many", count=hours)
    minutes_text = _t(lang, "minutes_one" if rest == 1 else "minutes_many", count=rest)
    if hours and rest:
        return _t(lang, "hours_minutes", hours=hours_text, minutes=minutes_text)
    return hours_text if hours else minutes_text


def duration(minutes: int) -> str:
    """Format minutes tersely (``45 min``, ``1 h 30 min``) for email-draft facts.

    The extension-email validator matches these exact forms; student-facing
    explanations use ``duration_words`` instead.
    """
    hours, rest = divmod(minutes, 60)
    if not hours:
        return f"{rest} min"
    return f"{hours} h" if not rest else f"{hours} h {rest} min"


def _series(parts: Sequence[str], lang: Lang) -> str:
    """Join independent clauses as ``a``, ``a, and b`` or ``a, b, and c``.

    Spanish uses no serial comma: ``a y b``, ``a, b y c``.
    """
    if lang == "es":
        return join_es(list(parts))
    *rest, last = parts
    return ", ".join(rest) + ", and " + last if rest else last


_RANK = {Importance.LOW: 0, Importance.NORMAL: 1, Importance.HIGH: 2}


def _triage_lead(
    request: ScheduleRequest, shortfalls: Sequence[TaskShortfall], lang: Lang
) -> str:
    """Say what still fits: all work above the most important cut task.

    The lead only claims a fit for priorities that some task with work
    actually has and that no shortfall touches.
    """
    worst = max(_RANK[item.importance] for item in shortfalls)
    paced = request.head_start_targets()
    present = {
        _RANK[task.importance]
        for task in request.tasks
        if task.required_blocks and task.id not in paced
    }
    if worst == _RANK[Importance.LOW] and present - {worst}:
        return _t(lang, "triage_lead_important")
    if worst == _RANK[Importance.NORMAL] and _RANK[Importance.HIGH] in present:
        return _t(lang, "triage_lead_high")
    return _t(lang, "triage_lead_some")


def explain_triage(
    request: ScheduleRequest,
    shortfalls: Sequence[TaskShortfall],
    titles: Mapping[str, str],
    *,
    lang: Lang = "en",
) -> str:
    """Summarize a triage plan: what fits, what is cut short, and why.

    ``shortfalls`` comes from the validated plan (``SolveResult.shortfalls``),
    in task order. The reason is the first deadline whose work exceeds the
    free study time before it, as in :func:`explain_infeasible`, or the
    combination of rules when no single deadline is over capacity.
    """
    if not shortfalls:
        return _t(lang, "everything_fits")
    fallback = _t(lang, "an_assignment")
    parts = [
        _t(lang, "triage_skipped", name=titles.get(item.task_id, fallback))
        if not item.planned_minutes
        else _t(
            lang,
            "triage_partial",
            name=titles.get(item.task_id, fallback),
            planned=duration_words(item.planned_minutes, lang=lang),
            remaining=duration_words(item.remaining_minutes, lang=lang),
        )
        for item in shortfalls
    ]
    details = _series(parts, lang)
    capacity = capacity_shortfalls(request)
    helped = False
    if capacity:
        first = capacity[0]
        opened = _opened(request)
        # The same test as ``rest_conflict``, so the offer and the button agree.
        helped = any(_rest_gain(item, opened) for item in capacity)
        kept = (
            _t(lang, "triage_rest_kept", rest=rest_summary(request.rest, lang=lang))
            if _rest_gain(first, opened)
            else ""
        )
        reason = _t(
            lang,
            "triage_capacity",
            due=local_label(first.due, request.timezone, lang=lang),
            required=duration_words(first.required_minutes, lang=lang),
            available=duration_words(first.available_minutes, lang=lang),
            kept=kept,
        )
    else:
        # No capacity certificate: name the binding rules without claiming
        # that no better plan exists (a timed-out search may return a hint),
        # or that rest time would help.
        rules = _t(
            lang,
            "triage_rules_rest"
            if _rest_kept(request) and request.rest_block_starts()
            else "triage_rules_plain",
        )
        reason = _t(lang, "triage_combined", rules=rules)
    closing = _t(lang, "triage_close_rest" if helped else "triage_close")
    return _t(
        lang,
        "triage",
        lead=_triage_lead(request, shortfalls, lang),
        details=f"{details[0].upper()}{details[1:]}",
        reason=reason,
        closing=closing,
    )


def explain_head_starts(
    request: ScheduleRequest,
    sessions: Sequence[Session],
    titles: Mapping[str, str],
    *,
    lang: Lang = "en",
) -> list[str]:
    """Explain each head start on work due after the window, in task order.

    A full head start is the task's fair share of the time until it is due
    (``ScheduleRequest.head_start_targets``). A short or missing one ran out
    of free daytime: the solver plans head starts after work due sooner, in
    daytime only and never past six hours on a day (see
    ``scheduling.solver``), within busy time, study hours and daily limits.
    Targets of zero (the window is already over) are not mentioned.
    """
    lines: list[str] = []
    for item in head_start_progress(request, sessions):
        if not item.target_minutes:
            continue
        name = titles.get(item.task_id, _t(lang, "an_assignment"))
        due = local_day(item.due.astimezone(ZoneInfo(request.timezone)), lang=lang)
        # The free daytime can run out for many reasons (busy time, study
        # hours, the daily limit, work due sooner, the six-hour day), so the
        # reason names the rules head starts follow, not one binding limit.
        rule = _t(lang, "head_start_rule")
        if not item.planned_minutes:
            lines.append(_t(lang, "head_start_none", name=name, due=due, rule=rule))
            continue
        lead = _t(
            lang,
            "head_start_lead",
            name=name,
            due=due,
            planned=duration_words(item.planned_minutes, lang=lang),
            remaining=duration_words(item.remaining_minutes, lang=lang),
        )
        if item.missing_blocks:
            lines.append(
                _t(
                    lang,
                    "head_start_short",
                    lead=lead,
                    target=duration_words(item.target_minutes, lang=lang),
                    rule=rule,
                )
            )
        else:
            lines.append(_t(lang, "head_start_full", lead=lead))
    return lines


# A week: day labels within one week can be bare weekday names.
_WEEK = 7


def _day_list(days: Sequence[date], lang: Lang) -> str:
    """Name review days as ``Tue, Thu and Sat``, with dates past one week."""
    span = (days[-1] - days[0]).days if days else 0
    labels = [
        short_weekday(lang, day)
        if span < _WEEK
        else f"{short_weekday(lang, day)} {short_date(lang, day)}"
        for day in days
    ]
    return _and(labels, lang)


def _free_days(request: ScheduleRequest, task: Task) -> int:
    """Count local days with a free daytime block before the task is due."""
    zone = ZoneInfo(request.timezone)
    return len(
        {
            start.astimezone(zone).date()
            for start in request.free_block_starts()
            if start + BLOCK <= task.due and not is_night(start, request.timezone)
        }
    )


def explain_spacing(
    request: ScheduleRequest,
    sessions: Sequence[Session],
    titles: Mapping[str, str],
    *,
    lang: Lang = "en",
) -> list[str]:
    """Say how each exam's review is spread over the days before it.

    Spread review (see ``scheduling.spacing.exam_spacing``) names its days.
    Review that could not be spread says why, calmly: too few free days
    before the exam, or other work and limits filling the rest. Exams with
    nothing planned, and head-start exams that could not be spread (the head
    start's own line covers them), get no line.
    """
    tasks = {task.id: task for task in request.tasks}
    paced = request.head_start_targets()
    lines: list[str] = []
    for report in exam_spacing(request, sessions):
        if not report.days:
            continue
        name = titles.get(report.task_id, _t(lang, "the_exam"))
        days = _day_list(report.days, lang)
        if report.spread:
            lines.append(_t(lang, "spacing_spread", name=name, days=days))
            continue
        if report.task_id in paced:
            continue
        free = _free_days(request, tasks[report.task_id])
        # Only when the plan uses exactly the free daytime days; review in
        # night-only time, say, is named by its days instead.
        if 0 < free < MIN_REVIEW_DAYS and free == len(report.days):
            lines.append(
                _t(lang, "spacing_one_day", name=name)
                if free == 1
                else _t(lang, "spacing_few_days", name=name, free=free)
            )
        else:
            lines.append(_t(lang, "spacing_room", name=name, days=days))
    return lines


def _overlaps_busy(session: Session, request: ScheduleRequest) -> bool:
    """Report whether a block now collides with busy or blocked time."""
    return any(
        session.start < busy.end and busy.start < session.end for busy in request.busy
    )


def _outside_study_hours(session: Session, request: ScheduleRequest) -> bool:
    """Report whether a block no longer fits inside any study window."""
    windows = request.study_windows
    return windows is not None and not any(
        window.start <= session.start and session.end <= window.end
        for window in windows
    )


@dataclass(frozen=True, order=True)
class _MoveReason:
    """Why a block left its old time; a lower ``rank`` is the stronger reason.

    ``rest`` reasons name a rest rule and read "<rule>, so this moved";
    the others read "moved ... because <text>".
    """

    rank: int
    text: str
    rest: bool = False


def _move_reason(
    previous: Session, request: ScheduleRequest, lang: Lang
) -> _MoveReason:
    """Name the input change that displaced a block from its old time."""
    if _overlaps_busy(previous, request):
        return _MoveReason(0, _t(lang, "move_busy"))
    if not request.rest_allowed_once and (
        found := request.rest.first_rest(
            previous.start, previous.end, ZoneInfo(request.timezone)
        )
    ):
        # Named from the first rest minute itself, so a block that runs into
        # a day off or a meal names that day or meal.
        rule, local = found
        return _MoveReason(
            1, rest_reason(request.rest, rule, local, lang=lang), rest=True
        )
    if _outside_study_hours(previous, request):
        return _MoveReason(2, _t(lang, "move_outside"))
    return _MoveReason(3, _t(lang, "move_other"))


def _wall(value: time, lang: Lang) -> str:
    """Format a wall-clock time as ``8:30 AM`` (``08:30`` in Spanish)."""
    return clock(lang, value)


def _wall_range(meal: MealWindow, lang: Lang) -> str:
    """Format a meal window as ``12:00-1:00 PM`` (one AM/PM when shared)."""
    end = _wall(meal.end, lang)
    if lang != "es" and (meal.start.hour < HALF_DAY) == (meal.end.hour < HALF_DAY):
        start = meal.start
        return f"{start.hour % HALF_DAY or HALF_DAY}:{start.minute:02d}-{end}"
    return f"{_wall(meal.start, lang)}-{end}"


def _and(parts: Sequence[str], lang: Lang) -> str:
    """Join items as ``a``, ``a and b`` or ``a, b, and c`` (``a, b y c``)."""
    return join_and(lang, list(parts))


def rest_summary(rest: RestRules, *, lang: Lang = "en") -> str:
    """Describe the rest rules in one phrase, as plans and messages quote them.

    For example ``Sundays off, 12:00-1:00 PM kept free for meals, and no
    study after 10:00 PM``.
    """
    parts: list[str] = []
    if rest.days_off:
        # "Sundays" in English; Spanish has its own plural weekday names.
        names = WEEKDAYS_PLURAL_ES if lang == "es" else WEEKDAYS_EN
        days = [_t(lang, "rest_day_plural", day=names[day]) for day in rest.days_off]
        parts.append(_t(lang, "rest_days_off", days=_and(days, lang)))
    if rest.meals:
        windows = _and([_wall_range(meal, lang) for meal in rest.meals], lang)
        key = "rest_meals_one" if len(rest.meals) == 1 else "rest_meals_many"
        parts.append(_t(lang, key, windows=windows))
    if rest.no_study_before is not None:
        parts.append(
            _t(lang, "rest_no_before", time=at_clock(lang, rest.no_study_before))
        )
    if rest.no_study_after is not None:
        parts.append(
            _t(lang, "rest_no_after", time=at_clock(lang, rest.no_study_after))
        )
    return _and(parts, lang)


def rest_reason(
    rest: RestRules, rule: RestRule, local: datetime, *, lang: Lang = "en"
) -> str:
    """Name one rule as the reason a moment is kept free.

    ``local`` is the moment in the plan's time zone, so a day off reads
    "Sunday is your day off" and a meal names its own window.
    """
    if rule is RestRule.DAY_OFF:
        return _t(lang, "reason_day_off", day=weekday_name(lang, local.weekday()))
    if rule is RestRule.MEAL:
        return _t(lang, "reason_meal", window=_meal_window(rest, local, lang))
    if rule is RestRule.NO_STUDY_AFTER and rest.no_study_after is not None:
        return _t(lang, "reason_after", time=at_clock(lang, rest.no_study_after))
    if rest.no_study_before is not None:
        return _t(lang, "reason_before", time=at_clock(lang, rest.no_study_before))
    return _t(lang, "reason_rest")


def _meal_window(rest: RestRules, local: datetime, lang: Lang) -> str:
    """Name the meal window that covers ``local``, or "that time"."""
    meal = next((m for m in rest.meals if m.covers(local.time())), None)
    return _wall_range(meal, lang) if meal else _t(lang, "that_time")


def _rest_place(rest: RestRules, rule: RestRule, local: datetime, lang: Lang) -> str:
    """Say where borrowed rest time was: ``Sunday, your day off`` and so on."""
    if rule is RestRule.DAY_OFF:
        return _t(lang, "place_day_off", day=weekday_name(lang, local.weekday()))
    if rule is RestRule.MEAL:
        return _t(lang, "place_meal", window=_meal_window(rest, local, lang))
    if rule is RestRule.NO_STUDY_AFTER and rest.no_study_after is not None:
        return _t(lang, "place_after", time=at_clock(lang, rest.no_study_after))
    if rest.no_study_before is not None:
        return _t(lang, "place_before", time=at_clock(lang, rest.no_study_before))
    return _t(lang, "place_rest")


def explain_rest(
    request: ScheduleRequest, sessions: Sequence[Session], *, lang: Lang = "en"
) -> list[str]:
    """Say what rest a plan keeps, or what it borrowed when allowed once.

    Empty without rest rules. Otherwise one line: the rules the plan kept,
    or, for an "allow this once" plan, how much rest time it used and where
    (it uses rest time only where nothing else was left).
    """
    rest = request.rest
    if rest.is_empty:
        return []
    if not request.rest_allowed_once:
        return [_t(lang, "rest_protected", summary=rest_summary(rest, lang=lang))]
    zone = ZoneInfo(request.timezone)
    minutes = 0
    places: list[str] = []
    # Count and name rest time minute by minute, so a session that is only
    # partly rest time, or runs into a day off, is reported exactly.
    for session in sorted(sessions, key=lambda s: s.start):
        moment = session.start
        while moment < session.end:
            local = moment.astimezone(zone)
            if (rule := rest.rule_at(local)) is not None:
                minutes += 1
                place = _rest_place(rest, rule, local, lang)
                if place not in places:
                    places.append(place)
            moment = moment.replace(second=0, microsecond=0) + MINUTE
    if not minutes:
        return [_t(lang, "rest_unused")]
    return [
        _t(
            lang,
            "rest_used",
            duration=duration_words(minutes, lang=lang),
            places="; ".join(places),
        )
    ]


def local_range(session: Session, timezone: str, *, lang: Lang = "en") -> str:
    """Format a session as ``Wed, Nov 25, 2:00-4:00 PM``.

    AM or PM is named once when both ends share it; the end gets its own date
    when it falls on another day.
    """
    zone = ZoneInfo(timezone)
    start, end = session.start.astimezone(zone), session.end.astimezone(zone)
    if end.date() != start.date():
        return (
            f"{local_label(start, timezone, lang=lang)}-"
            f"{local_label(end, timezone, lang=lang)}"
        )
    shared = _is_am(start) == _is_am(end)
    return (
        f"{local_day(start, lang=lang)}, "
        f"{_clock(start, meridiem=not shared, lang=lang)}-{_clock(end, lang=lang)}"
    )


def merged_sessions(sessions: Sequence[Session]) -> list[Session]:
    """Merge back-to-back blocks, ordering ties on start by task for determinism."""
    return sorted(session_blocks(sessions), key=lambda s: (s.start, s.task_id))


def grouped_moves(moves: Sequence[MovedSession]) -> list[list[MovedSession]]:
    """Group moves whose old and new blocks both continue the previous move."""
    groups: list[list[MovedSession]] = []
    for move in sorted(
        moves, key=lambda m: (m.current.start, m.previous.start, m.current.task_id)
    ):
        last = groups[-1][-1] if groups else None
        if (
            last is not None
            and last.current.task_id == move.current.task_id
            and last.current.end == move.current.start
            and last.previous.end == move.previous.start
        ):
            groups[-1].append(move)
        else:
            groups.append([move])
    return groups


@dataclass(frozen=True)
class ExplainedMove:
    """A moved run and the explanation for its previous time."""

    previous: Session
    current: Session
    reason: str
    explanation: str


def explain_moves(
    changes: PlanDiff,
    request: ScheduleRequest,
    titles: Mapping[str, str],
    *,
    lang: Lang = "en",
) -> tuple[ExplainedMove, ...]:
    """Describe moved runs for the plan explanation and the calendar replay."""
    zone = request.timezone
    fallback = _t(lang, "study_block")
    moves: list[ExplainedMove] = []
    for group in grouped_moves(changes.moved):
        title = titles.get(group[0].current.task_id, fallback)
        previous = session_blocks(m.previous for m in group)[0]
        current = session_blocks(m.current for m in group)[0]
        # Report the strongest reason found on any block of the run.
        reason = min(_move_reason(m.previous, request, lang) for m in group)
        span = _t(
            lang,
            "move_span",
            old=local_range(previous, zone, lang=lang),
            new=local_range(current, zone, lang=lang),
        )
        # A rest rule is named first: "Sunday is your day off, so this moved".
        key = "moved_rest" if reason.rest else "moved"
        moves.append(
            ExplainedMove(
                previous,
                current,
                f"{reason.text[:1].upper()}{reason.text[1:]}.",
                _t(lang, key, title=title, reason=reason.text, span=span),
            )
        )
    return tuple(moves)


def explain_changes(
    changes: PlanDiff,
    request: ScheduleRequest,
    titles: Mapping[str, str],
    *,
    lang: Lang = "en",
    moves: Sequence[ExplainedMove] | None = None,
) -> list[str]:
    """Describe each moved, added and removed future session in one sentence.

    Back-to-back 30-minute blocks of one task are reported as a single session,
    as the UI shows them. Lines are ordered moved, added, removed, each by time.
    """
    zone = request.timezone
    fallback = _t(lang, "study_block")
    if moves is None:
        moves = explain_moves(changes, request, titles, lang=lang)
    lines = [move.explanation for move in moves]
    for session in merged_sessions(changes.added):
        title = titles.get(session.task_id, fallback)
        lines.append(
            _t(lang, "added", title=title, when=local_range(session, zone, lang=lang))
        )
    for session in merged_sessions(changes.removed):
        title = titles.get(session.task_id, fallback)
        lines.append(
            _t(lang, "removed", title=title, when=local_range(session, zone, lang=lang))
        )
    return lines


def _plain_and(names: Sequence[str], lang: Lang) -> str:
    """Join names as ``a``, ``a and b`` or ``a, b and c`` (no serial comma)."""
    if lang == "es":
        return join_es(list(names))
    return (
        names[0] if len(names) == 1 else (", ".join(names[:-1]) + " and " + names[-1])
    )


def explain_order(
    request: ScheduleRequest,
    sessions: Sequence[Session],
    titles: Mapping[str, str],
    *,
    lang: Lang = "en",
) -> list[str]:
    """Say which planned work waits for other planned work (stage order).

    Only links where both tasks have planned blocks are described, since the
    plan only orders those. A simple chain (each step after exactly one other,
    as an assignment's stages are) reads as one line in planned order; any
    other task with links gets its own line naming what it follows.
    """
    planned = {session.task_id for session in sessions}
    before = {
        task.id: sorted(p for p in task.prerequisite_ids if p in planned)
        for task in request.tasks
        if task.id in planned
    }
    after: dict[str, list[str]] = {task_id: [] for task_id in before}
    for task_id, prerequisites in before.items():
        for prerequisite in prerequisites:
            after[prerequisite].append(task_id)
    first = {
        task_id: min(s.start for s in sessions if s.task_id == task_id)
        for task_id in before
    }

    def name(task_id: str) -> str:
        return titles.get(task_id, _t(lang, "an_assignment"))

    lines: list[str] = []
    covered: set[str] = set()
    heads = sorted(
        (t for t in before if not before[t] and after[t]), key=first.__getitem__
    )
    for head in heads:
        chain = [head]
        while len(after[chain[-1]]) == 1 and len(before[after[chain[-1]][0]]) == 1:
            chain.append(after[chain[-1]][0])
        if len(chain) > 1 and len(after[chain[-1]]) == 0:
            covered.update(chain[1:])
            steps = _t(lang, "order_then").join(name(t) for t in chain)
            lines.append(_t(lang, "order_chain", chain=steps))
    for task_id in sorted(before, key=first.__getitem__):
        if before[task_id] and task_id not in covered:
            names = sorted(name(p) for p in before[task_id])
            key = "order_after_one" if len(names) == 1 else "order_after_many"
            lines.append(
                _t(lang, key, name=name(task_id), joined=_plain_and(names, lang))
            )
    return lines


def explain_waiting(
    waiting: Sequence[str], titles: Mapping[str, str], *, lang: Lang = "en"
) -> list[str]:
    """Say which later steps are held back until the steps before them are done.

    ``waiting`` are task ids the intake adapter left out of this plan because
    an earlier step is unfinished (``IntakeScheduleRequest.waiting``).
    """
    if not waiting:
        return []
    names = [titles.get(task_id, _t(lang, "an_assignment")) for task_id in waiting]
    return [_t(lang, "waiting", joined=_plain_and(names, lang))]
