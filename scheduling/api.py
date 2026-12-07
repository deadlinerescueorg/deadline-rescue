"""Generate, revise, approve, and export workspace schedule versions.

Text the student reads (plan explanations, what-if summaries, the recap,
pace suggestions and error details) is written in the language the request
asks for (``X-Chat-Language``, then ``Accept-Language``; see
``scheduling.language``). Endpoints declare ``lang: RequestLanguage``, and
errors are raised as ``LocalizedHTTPException`` from the ``SCHEDULING_ERRORS``
catalog. Plan text is not stored in a language: explanations are derived from
the stored plan on every read, so a stored version reads in either language.
The one stored preference is the workspace's UI language (``/language``), for
the calendar feed, which calendar apps fetch with no language header.
"""

import json
import logging
import os
import sqlite3
import threading
from collections import OrderedDict
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal, cast
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Request,
    Response,
)
from fastapi.responses import PlainTextResponse
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from intake import stages
from intake.api import (
    MAX_TASKS,
    BodyLimitRoute,
    Confirmation,
    Confirmed,
    Finished,
    FinishRequest,
    Owner,
    PlanningInputs,
    PlanVersion,
    Short,
    Task,
    TaskUpdate,
    check_recorded,
    edited_task,
    expire_workspace_cookie,
    finish_task,
    log_work_capped,
    planning_inputs,
    read_planning_inputs,
    require_time,
    trial_inputs,
    write_task_links,
)
from intake.api import Session as HistorySession
from intake.api import app as intake_app
from intake.api import confirm as intake_confirm
from intake.api import database as intake_database
from intake.api import delete_owner_data as delete_intake_data

from .checkins import (
    CheckIn,
    Outcome,
    session_blocks,
    session_id_for,
    split_by_local_day,
)
from .constraints import RestSettings, StudentConstraints, apply_constraints
from .explain import (
    ExplainedMove,
    explain_changes,
    explain_head_starts,
    explain_infeasible,
    explain_moves,
    explain_order,
    explain_rest,
    explain_spacing,
    explain_triage,
    explain_waiting,
    rest_conflict,
    status_text,
)
from .export import StoredPlanVersion, export_feed_ics, export_plan_ics
from .feed import (
    FEED_PATH,
    FeedRateLimiter,
    hash_token,
    install_log_redaction,
    is_well_formed,
    new_token,
)
from .intake_adapter import IntakeScheduleRequest, request_from_intake
from .language import (
    LANGUAGE_HEADER,
    Lang,
    LocalizedHTTPException,
    RequestLanguage,
    explicit_language,
    install_localized_errors,
)
from .models import (
    BLOCK_MINUTES,
    WINDOW_DAYS,
    ScheduleRequest,
    Session,
    as_utc,
    normalize_future_sessions,
)
from .pace_report import (
    PaceReport,
    apply_suggestions,
    build_report,
)
from .pace_report import (
    pace_tasks as _pace_tasks,
)
from .plan_store import (
    MAX_UNAPPROVED_DRAFTS,
    PlanStore,
    StaleConstraintsError,
    StalePinsError,
    StaleReminderError,
    UnreadableVersionError,
)
from .recap import Recap, build_recap
from .reminders import REMINDER_CHOICES
from .replan import PlanDiff, ReplanResult, plan_changes, replan_schedule
from .slot_options import SlotOption, option_sessions, slot_options
from .solver import SolveResult, SolveStatus, solve_schedule
from .texts_errors import SCHEDULING_ERRORS
from .validation import TaskShortfall, ViolationCode, task_shortfalls, validate_schedule
from .whatif import WhatIfFacts, WhatIfStatus, what_if_status, what_if_summary

router = APIRouter(prefix="/api/scheduling")
logger = logging.getLogger(__name__)

# The feed URL is a credential, and web servers log request paths: strip the
# token from their access logs as soon as this module is loaded.
install_log_redaction()


class PreviewRequest(BaseModel):
    """Calendar anchor and time zone selected for the draft.

    ``triage`` asks for the best plan anyway when the work cannot all fit:
    the result is then ``triage`` with per-task shortfalls instead of
    ``infeasible`` (see ``solver.solve_schedule``). Work that fits still gets
    an ordinary complete plan.

    ``allow_rest_once`` is the student's "allow this once": this one draft
    may use rest time (days off, meal times, before or after study times),
    but only where nothing else is left. The saved rest rules are unchanged
    and apply again to the next plan.
    """

    model_config = ConfigDict(extra="forbid")
    start_date: date
    timezone: Short
    triage: bool = False
    allow_rest_once: bool = False


@dataclass(frozen=True)
class SchedulePreview:
    """A solver outcome with the calendar fields needed to display the draft.

    ``explanation`` is plain text derived deterministically from the solved
    request, or None when there is nothing to explain:

    * ``infeasible``: the first deadline whose work exceeds the free study
      time before it (minutes needed versus available), or a note that only
      the combination of ordering, limits and busy time fails.
    * ``feasible``/``optimal`` replans with changes: one line per moved,
      added or removed future block, joined with newlines. None when the
      replan changed nothing and for first drafts without head starts.
    * ``triage``: a calm summary of what fits, each task cut short or
      skipped (``result.shortfalls``) and why, followed by any change lines.
    * Planned outcomes (``feasible``, ``optimal``, ``triage``) also say, for
      each assignment due after the window, how much of its fair share is
      planned now as a head start, ahead of any change lines.
    * ``unresolved``, ``solver_error``, ``invalid_plan``: the status text,
      which says the search is not proof that the work cannot fit and that
      nothing was changed.

    ``at_risk`` is empty unless the status is ``infeasible``. Then it lists
    the task ids the best triage plan would cut short (the same shortfalls
    a triage draft reports), largest missing time first, then earliest
    deadline, so the UI can start the extension email on the worst one.

    ``rest_conflict`` is true when the work does not all fit (``infeasible``
    or ``triage``) and allowing rest time once would help, by the capacity
    count (see ``explain.rest_conflict``), so the UI can offer "allow this
    once" and a way to the Rest settings. Plans with rest rules also say
    what rest they kept, or what rest time an allowed-once plan used.

    replay_moves pairs the old and new times of each moved run with its
    explanation in the response language.
    """

    start_date: date
    timezone: str
    result: SolveResult
    excluded_task_ids: tuple[str, ...]
    version_id: str | None
    changes: PlanDiff | None = None
    history_entry: PlanVersion | None = None
    explanation: str | None = None
    at_risk: tuple[str, ...] = ()
    rest_conflict: bool = False
    replay_moves: tuple[ExplainedMove, ...] = ()


@dataclass(frozen=True)
class ApprovalReceipt:
    """Server-recorded approval for one immutable version."""

    version_id: str
    approved_at: datetime


@dataclass(frozen=True)
class ApprovedSchedule:
    """An approved snapshot and its freshness against the current workspace.

    A triage snapshot also carries its shortfalls and their explanation, so
    a restored plan is never shown as covering everything.
    """

    version_id: str
    approved_at: datetime
    start_date: date
    timezone: str
    sessions: tuple[Session, ...]
    titles: dict[str, str]
    inputs_changed: bool
    shortfalls: tuple[TaskShortfall, ...] = ()
    explanation: str | None = None
    checkins: tuple[CheckIn, ...] = ()
    valid: bool = True
    invalid_reason: str | None = None


@dataclass(frozen=True)
class LatestApproval:
    """The most recent approval, if the workspace has one."""

    plan: ApprovedSchedule | None


def planning_time() -> datetime:
    """Provide the server's current time as the earliest possible start."""
    return datetime.now(UTC)


def plan_store() -> PlanStore:
    """Open the scheduling sidecar selected for this app."""
    return PlanStore(Path(os.getenv("DEADLINE_PLAN_DB", "deadline-plans.sqlite3")))


PlanningTime = Annotated[datetime, Depends(planning_time)]
PlanStorage = Annotated[PlanStore, Depends(plan_store)]


@dataclass(frozen=True)
class PlanningContext:
    """Whose plan, which store, the planning clock and the reader's language.

    The endpoints that solve or summarise a plan take these together. The
    agent's tools build one directly in the student's language and ask
    :class:`Draft` for the English wording their report to the model uses.
    """

    owner: str
    store: PlanStore
    now: datetime
    lang: Lang = "en"


def planning_context(
    owner: Owner, store: PlanStorage, now: PlanningTime, lang: RequestLanguage
) -> PlanningContext:
    """FastAPI dependency: the planning context of this request."""
    return PlanningContext(owner, store, now, lang)


Planning = Annotated[PlanningContext, Depends(planning_context)]


def _history_entry(plan: StoredPlanVersion, lang: Lang = "en") -> PlanVersion:
    """Present the same immutable draft used for validation and export in intake.

    A triage draft's explanation is written in ``lang`` from the stored plan.
    """
    titles = dict(plan.titles)
    entry = PlanVersion(
        start_date=plan.request.start_date.isoformat(),
        timezone=plan.request.timezone,
        version=plan.version_id,
        recorded=plan.request.now.isoformat(),
        sessions=[
            HistorySession.model_validate(
                {
                    "task_id": slot.task_id,
                    "title": titles[slot.task_id],
                    "start": slot.start,
                    "end": slot.end,
                }
            )
            for slot in plan.sessions
        ],
    )
    if plan.triage:
        gaps = task_shortfalls(plan.request, plan.sessions)
        entry["shortfalls"] = [asdict(gap) for gap in gaps]
        entry["explanation"] = explain_triage(plan.request, gaps, titles, lang=lang)
    return entry


def _input_revision(
    inputs: PlanningInputs, constraints: StudentConstraints | None = None
) -> str:
    """Fingerprint the current tasks, labels, links, occupied intervals and limits.

    Empty or absent student constraints and links leave the fingerprint
    unchanged, so versions saved before either existed stay current.
    """
    tasks = sorted(
        (
            task["id"],
            task["due"],
            task["minutes"],
            task["priority"],
            task["title"],
            task["course"],
        )
        for task in inputs["tasks"]
    )
    busy = sorted({(interval["start"], interval["end"]) for interval in inputs["busy"]})
    data: tuple[object, ...] = (tasks, busy)
    if busy or inputs["calendars"]:
        data += (inputs["calendars"],)
    # Links (stage order) only join the fingerprint when there are some, so
    # versions saved before they existed stay current.
    links = sorted(
        (task["id"], prerequisite)
        for task in inputs["tasks"]
        for prerequisite in task.get("prerequisites", [])
    )
    if links:
        data += (("links", links),)
    # Likewise exams: marking or unmarking one changes the plan.
    exams = sorted(task["id"] for task in inputs["tasks"] if task.get("kind") == "exam")
    if exams:
        data += (("exams", exams),)
    if constraints is not None and not constraints.is_empty:
        data += (("constraints", constraints.fingerprint()),)
    return sha256(json.dumps(data).encode()).hexdigest()


def _owned_version(owner: str, version_id: str, store: PlanStore) -> StoredPlanVersion:
    """Find a version belonging to the current workspace.

    Unknown versions answer 404, which also covers unapproved drafts pruned
    beyond the newest ``MAX_UNAPPROVED_DRAFTS``. A stored version that no
    longer decodes answers 410 rather than a server error.
    """
    try:
        plan = store.get(owner, version_id)
    except UnreadableVersionError as error:
        raise LocalizedHTTPException(
            410, SCHEDULING_ERRORS, "version_unreadable"
        ) from error
    if plan is None:
        raise LocalizedHTTPException(
            404, SCHEDULING_ERRORS, "version_unavailable", count=MAX_UNAPPROVED_DRAFTS
        )
    return plan


def current_version(owner: str, version_id: str, store: PlanStore) -> StoredPlanVersion:
    """Check that an owned version still matches the current inputs."""
    plan = _owned_version(owner, version_id, store)
    if plan.input_revision != _plan_revision(owner, plan, store):
        raise LocalizedHTTPException(409, SCHEDULING_ERRORS, "inputs_changed")
    return plan


def workspace_revision(owner: str, store: PlanStore) -> str:
    """Fingerprint the owner's current intake inputs and declared constraints."""
    return _input_revision(planning_inputs(owner), store.constraints(owner))


def _plan_revision(owner: str, plan: StoredPlanVersion, store: PlanStore) -> str:
    """Fingerprint the inputs as ``plan`` sees them.

    Work the student checked in as ``done`` is exactly what the plan asked for,
    so it is added back to the remaining minutes: doing the plan does not make
    the plan look out of date. Partly work changes the remaining minutes, and a
    missed session changes the fingerprint directly because it logs nothing,
    so both leave the approval needing a refresh.
    """
    done: dict[str, int] = {}
    missed: list[str] = []
    for checkin in store.checkins(owner, plan.version_id):
        if checkin.outcome == "done":
            done[checkin.task_id] = (
                done.get(checkin.task_id, 0) + checkin.logged_minutes
            )
        elif checkin.outcome == "missed":
            missed.append(checkin.session_id)
    inputs = planning_inputs(owner)
    if done:
        inputs["tasks"] = [
            {**task, "minutes": task["minutes"] + done.get(task["id"], 0)}
            for task in inputs["tasks"]
        ]
    revision = _input_revision(inputs, store.constraints(owner))
    if not missed:
        return revision
    return sha256(json.dumps([revision, sorted(missed)]).encode()).hexdigest()


def logged_work(owner: str) -> list[tuple[datetime, int]]:
    """Read the owner's intake work entries as (recorded instant, minutes).

    Entries whose timestamp cannot be read as a timezone-aware instant are
    skipped rather than failing the plan.
    """
    with intake_database() as db:
        return _read_logged_work(db, owner)


def _read_logged_work(db: sqlite3.Connection, owner: str) -> list[tuple[datetime, int]]:
    rows = db.execute(
        "SELECT recorded, minutes FROM intake_work WHERE owner=?", (owner,)
    )
    entries: list[tuple[datetime, int]] = []
    for recorded, minutes in rows:
        try:
            stamp = datetime.fromisoformat(recorded)
        except (TypeError, ValueError):
            continue
        if stamp.tzinfo is not None and isinstance(minutes, int):
            entries.append((stamp, minutes))
    return sorted(entries)


def workspace_request(
    owner: str, body: PreviewRequest, now: datetime, store: PlanStore
) -> IntakeScheduleRequest:
    """Build the request a new draft would use from the owner's current inputs."""
    adapted = _adapt_workspace(
        planning_inputs(owner), body, now, store.constraints(owner), logged_work(owner)
    )
    return replace(adapted, request=adapted.request.with_pins(store.pins(owner, now)))


def _adapt_workspace(
    inputs: PlanningInputs,
    body: PreviewRequest,
    now: datetime,
    constraints: StudentConstraints | None = None,
    logged: list[tuple[datetime, int]] | None = None,
) -> IntakeScheduleRequest:
    """Apply the requested planning window and student limits to saved inputs.

    Work logged today (in the request's time zone) uses up today's daily limit.
    ``allow_rest_once`` opens the saved rest rules for this request only.
    """
    covered = {
        c["source"]
        for c in inputs["calendars"]
        if c["first_day"] == body.start_date.isoformat()
        and c["timezone"] == body.timezone
    }
    sources = {c["source"] for c in inputs["calendars"]} | {
        b["source"] for b in inputs["busy"]
    }
    if sources - covered:
        raise LocalizedHTTPException(
            409,
            SCHEDULING_ERRORS,
            "reimport",
            sources=", ".join(sorted(sources - covered)),
        )
    try:
        adapted = request_from_intake(
            inputs,
            start_date=body.start_date,
            timezone=body.timezone,
            now=now,
            logged=logged or (),
        )
        request = adapted.request
        if constraints is not None:
            request = apply_constraints(request, constraints)
        if body.allow_rest_once:
            request = replace(request, rest_allowed_once=True)
        return replace(adapted, request=request)
    except (OverflowError, ValueError) as error:
        raise HTTPException(422, str(error)) from error


@dataclass(frozen=True)
class SolvedInputs:
    """The exact inputs and limits a request was built from."""

    inputs: PlanningInputs
    constraints: StudentConstraints | None
    pins: tuple[Session, ...] = ()
    work_entries: list[tuple[datetime, int]] | None = None

    @property
    def revision(self) -> str:
        """Fingerprint of what was solved, not of what is stored now."""
        return _input_revision(self.inputs, self.constraints)


# Triage answers by request. Equally weighted tasks can compete for one short
# stretch, and the solver runs in parallel, so two solves of the same request
# may leave different tasks short. The preview's at-risk ranking and the
# extension-email endpoint both ask "which tasks does triage leave short?"; they
# must get one answer, so it is solved once and shared. Free study blocks
# depend on ``now`` only through the half-hour grid, so ``now`` is floored to
# it in the key; entries age out as the clock moves on.
_TRIAGE_CACHE: OrderedDict[ScheduleRequest, SolveResult] = OrderedDict()
_TRIAGE_CACHE_SIZE = 16
_TRIAGE_LOCK = threading.Lock()


def _grid_now(request: ScheduleRequest) -> ScheduleRequest:
    """Return ``request`` with ``now`` floored to the 30-minute block grid."""
    moment = as_utc(request.now)
    floored = moment.replace(
        minute=moment.minute - moment.minute % BLOCK_MINUTES,
        second=0,
        microsecond=0,
    )
    return replace(request, now=floored)


def triage_cache_clear() -> None:
    """Forget every shared triage answer (used by tests)."""
    with _TRIAGE_LOCK:
        _TRIAGE_CACHE.clear()


def triage_result(request: ScheduleRequest) -> SolveResult:
    """Return the best-plan-anyway outcome of ``request``, solved once.

    The preview's ``at_risk`` list and the extension-email endpoint both read
    their shortfalls from here, so the assignment the picker starts on is
    always one the endpoint agrees is short.

    Raises:
        Exception: Whatever the solver raises; failures are not cached.
    """
    key = _grid_now(request)
    with _TRIAGE_LOCK:
        if key in _TRIAGE_CACHE:
            _TRIAGE_CACHE.move_to_end(key)
            return _TRIAGE_CACHE[key]
    result = solve_schedule(request, triage=True)
    if result.status not in (
        SolveStatus.FEASIBLE,
        SolveStatus.OPTIMAL,
        SolveStatus.TRIAGE,
    ):
        # A timeout or solver error is not an answer worth sharing; the next
        # reader should try again.
        return result
    with _TRIAGE_LOCK:
        # A concurrent solve of the same request may have finished first;
        # keep its answer so every reader sees one.
        result = _TRIAGE_CACHE.setdefault(key, result)
        while len(_TRIAGE_CACHE) > _TRIAGE_CACHE_SIZE:
            _TRIAGE_CACHE.popitem(last=False)
    return result


def _at_risk(request: ScheduleRequest, result: SolveResult) -> tuple[str, ...]:
    """Name the tasks an infeasible request would leave short, worst first.

    Uses the triage plan's shortfalls, so the answer matches what "Make the
    best plan anyway" would report. Empty when the request is not infeasible
    or triage cannot give an answer.
    """
    if (
        result.status != SolveStatus.INFEASIBLE
        or result.solver_status == "PIN_CONFLICT"
    ):
        return ()
    try:
        triage = triage_result(request)
    except Exception:
        # Advisory only: never lose the infeasible answer the student asked for.
        logger.exception("Could not rank the at-risk assignments")
        return ()
    due = {task.id: task.due for task in request.tasks}
    ranked = sorted(
        (item for item in triage.shortfalls if item.missing_minutes > 0),
        key=lambda item: (-item.missing_minutes, due[item.task_id], item.task_id),
    )
    return tuple(item.task_id for item in ranked)


def _explanation(
    adapted: IntakeScheduleRequest,
    result: SolveResult,
    change_lines: Sequence[str],
    titles: dict[str, str],
    lang: Lang = "en",
) -> str | None:
    """Explain an outcome from the solved request (see ``SchedulePreview``).

    Later steps the adapter held back (``adapted.waiting``) are named too.
    Written in ``lang`` at response time; nothing of it is stored.
    """
    request = adapted.request
    waiting = [task_id for task_id, _ in adapted.waiting]
    status = result.status
    sessions = result.sessions
    if result.solver_status == "PIN_CONFLICT":
        return SCHEDULING_ERRORS.text(lang, "pin_conflict")
    if status == SolveStatus.INFEASIBLE:
        return explain_infeasible(request, titles, lang=lang)
    if status in (SolveStatus.FEASIBLE, SolveStatus.OPTIMAL, SolveStatus.TRIAGE):
        lines = explain_rest(request, sessions, lang=lang)
        lines.extend(explain_head_starts(request, sessions, titles, lang=lang))
        lines.extend(explain_spacing(request, sessions, titles, lang=lang))
        lines.extend(explain_order(request, sessions, titles, lang=lang))
        lines.extend(explain_waiting(waiting, titles, lang=lang))
        lines.extend(change_lines)
        if status == SolveStatus.TRIAGE:
            lines.insert(
                0, explain_triage(request, result.shortfalls, titles, lang=lang)
            )
        return "\n".join(lines) or None
    return status_text(status, lang=lang)


@dataclass(frozen=True)
class Draft:
    """A solved draft or replan and what it was solved from, for in-process use.

    ``preview`` is the response the routes return, worded in the planning
    context's language. :meth:`explanation` words the same outcome in any
    language from the request that was solved, without solving again: the
    agent's tools show the student their own language and give the model
    English. Not a response model, and nothing of it is stored.
    """

    preview: SchedulePreview
    adapted: IntakeScheduleRequest
    names: dict[str, str]

    def explanation(self, lang: Lang) -> str | None:
        """``preview.explanation`` as it reads in ``lang``."""
        preview = self.preview
        lines = (
            explain_changes(
                preview.changes, self.adapted.request, self.names, lang=lang
            )
            if preview.changes is not None
            else []
        )
        return _explanation(self.adapted, preview.result, lines, self.names, lang)


def _draft_response(
    adapted: IntakeScheduleRequest,
    solved: SolvedInputs,
    ctx: PlanningContext,
    result: SolveResult | ReplanResult,
    *,
    limits_revision: int | None = None,
) -> Draft:
    """Save a validated outcome as a new draft and prepare its response.

    ``solved`` holds the values the request was built from, so the stored
    fingerprint describes exactly what was solved even if the student edits
    tasks or limits while the solver runs. The draft is saved for
    ``ctx.owner`` in ``ctx.store``; the response's text is in ``ctx.lang``.
    """
    inputs = solved.inputs
    changes = None
    if isinstance(result, ReplanResult):
        changes = result.changes
        result = result.schedule
    version_id = None
    entry = None
    names = {task["id"]: task["title"] for task in inputs["tasks"]}
    waiting = [task_id for task_id, _ in adapted.waiting]
    # Stored with the version: only tasks the request planned.
    titles = {
        task_id: title
        for task_id, title in names.items()
        if task_id not in adapted.excluded_task_ids and task_id not in waiting
    }
    if (result.sessions or changes is not None) and result.status in (
        SolveStatus.FEASIBLE,
        SolveStatus.OPTIMAL,
        SolveStatus.TRIAGE,
    ):
        snapshot = StoredPlanVersion(
            ctx.owner,
            uuid4().hex,
            adapted.request,
            result.sessions,
            tuple(sorted(titles.items())),
            input_revision=solved.revision,
            triage=result.status == SolveStatus.TRIAGE,
        )
        if limits_revision is not None and solved.constraints is not None:
            stored = ctx.store.save_draft(
                snapshot, updated_constraints=(solved.constraints, limits_revision)
            )
        else:
            stored = ctx.store.save_draft(snapshot)
        version_id = stored.version_id
        entry = _history_entry(stored, ctx.lang)
    moves = (
        explain_moves(changes, adapted.request, names, lang=ctx.lang)
        if changes is not None
        else ()
    )
    lines = (
        explain_changes(changes, adapted.request, names, lang=ctx.lang, moves=moves)
        if changes is not None
        else []
    )
    preview = SchedulePreview(
        adapted.request.start_date,
        adapted.request.timezone,
        result,
        adapted.excluded_task_ids,
        version_id,
        changes,
        entry,
        _explanation(adapted, result, lines, names, ctx.lang),
        _at_risk(adapted.request, result),
        rest_conflict(adapted.request, result),
        moves,
    )
    return Draft(preview, adapted, names)


@router.post("/preview")
def preview_schedule(body: PreviewRequest, ctx: Planning) -> SchedulePreview:
    """Solve confirmed work against the saved busy intervals in this workspace."""
    return draft_schedule(body, ctx).preview


def draft_schedule(body: PreviewRequest, ctx: PlanningContext) -> Draft:
    """Solve and save a draft as ``POST /preview`` does, keeping its inputs."""
    owner, store = ctx.owner, ctx.store
    inputs = planning_inputs(owner)
    constraints = store.constraints(owner)
    adapted = _adapt_workspace(inputs, body, ctx.now, constraints, logged_work(owner))
    adapted = replace(
        adapted, request=adapted.request.with_pins(store.pins(owner, ctx.now))
    )
    result = (
        solve_schedule(adapted.request, triage=True)
        if body.triage
        else solve_schedule(adapted.request)
    )
    return _draft_response(adapted, SolvedInputs(inputs, constraints), ctx, result)


@dataclass(frozen=True)
class ReplanInputs:
    """A replan's baseline, the exact request to solve and what it came from."""

    previous: StoredPlanVersion
    adapted: IntakeScheduleRequest
    solved: SolvedInputs


def replan_request(
    owner: str, version_id: str, body: PreviewRequest, now: datetime, store: PlanStore
) -> ReplanInputs:
    """Build the request a replan of ``version_id`` solves, for any caller.

    The request uses current confirmed work, busy times, logged work and
    prerequisite links (stage order), and keeps the baseline's completed
    sessions. Declared constraints replace the baseline's daily limit and
    study windows once a workspace has saved them; otherwise the baseline's
    apply. Rest rules only ever come from saved constraints, so they are
    always the current ones, and a baseline that was allowed rest time once
    does not pass that on: only this request's ``allow_rest_once`` does. Raises
    HTTPException 404 for an unknown version, 409 for calendars that need a
    reimport or a baseline that no longer fits the request, and 422 for bad
    input.
    """
    previous = _owned_version(owner, version_id, store)
    solved = SolvedInputs(
        planning_inputs(owner), store.constraints(owner), store.pins(owner, now)
    )
    return replan_from(owner, previous, solved, body, now)


def replan_from(
    owner: str,
    previous: StoredPlanVersion,
    solved: SolvedInputs,
    body: PreviewRequest,
    now: datetime,
) -> ReplanInputs:
    """Build the replan request of ``previous`` for the given inputs and limits.

    :func:`replan_request` passes the saved ones; the what-if preview passes
    the ones a proposed change would leave, so it solves exactly what saving
    the change and replanning would. Raises as :func:`replan_request` does.
    """
    inputs, constraints = solved.inputs, solved.constraints
    work = solved.work_entries
    adapted = _adapt_workspace(
        inputs, body, now, constraints, work if work is not None else logged_work(owner)
    )
    old_request = previous.request
    request = adapted.request
    try:
        request = replace(
            request,
            study_windows=(
                old_request.study_windows
                if constraints is None
                else request.study_windows
            ),
            daily_max_minutes=(
                old_request.daily_max_minutes
                if constraints is None
                else constraints.daily_max_minutes
            ),
            completed_sessions=old_request.completed_sessions,
        )
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    return ReplanInputs(
        previous, replace(adapted, request=request.with_pins(solved.pins)), solved
    )


@router.post("/versions/{version_id}/replan")
def replan_version(
    version_id: str, body: PreviewRequest, ctx: Planning
) -> SchedulePreview:
    """Revise a prior workspace plan using current confirmed work and busy times."""
    return draft_replan(version_id, body, ctx).preview


def draft_replan(version_id: str, body: PreviewRequest, ctx: PlanningContext) -> Draft:
    """Replan and save a draft as the replan route does, keeping its inputs."""
    plan = replan_request(ctx.owner, version_id, body, ctx.now, ctx.store)
    try:
        outcome = replan_schedule(
            plan.adapted.request,
            previous_sessions=plan.previous.sessions,
            triage=body.triage,
        )
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    return _draft_response(plan.adapted, plan.solved, ctx, outcome)


class PinUpdate(BaseModel):
    """Pin a stored session, or release a previously pinned time."""

    model_config = ConfigDict(extra="forbid")
    task_id: Short
    start: AwareDatetime
    enabled: bool
    version_id: Short | None = None


@dataclass(frozen=True)
class PinList:
    """The workspace's future pins."""

    pins: tuple[Session, ...]


@router.get("/pins")
def get_pins(ctx: Planning) -> PinList:
    """Read pins even when no plan is visible."""
    return PinList(ctx.store.pins(ctx.owner, ctx.now))


@router.put("/pins")
def set_pin(body: PinUpdate, ctx: Planning) -> PinList:
    """Pin an exact future study block from an owned version, or unpin it."""
    try:
        start = as_utc(body.start)
    except (OverflowError, ValueError) as error:
        raise LocalizedHTTPException(
            422, SCHEDULING_ERRORS, "bad_session_start"
        ) from error
    pin = Session(body.task_id, start, start)
    if body.enabled:
        if body.version_id is None or start < ctx.now:
            raise LocalizedHTTPException(
                409, SCHEDULING_ERRORS, "move_source_unavailable"
            )
        plan = current_version(ctx.owner, body.version_id, ctx.store)
        stored = next(
            (
                session
                for session in session_blocks(plan.sessions)
                if session.task_id == body.task_id and session.start == start
            ),
            None,
        )
        if stored is None:
            raise LocalizedHTTPException(422, SCHEDULING_ERRORS, "session_not_in_plan")
        pin = stored
    try:
        return PinList(
            ctx.store.set_pin(
                ctx.owner,
                pin,
                ctx.now,
                enabled=body.enabled,
                version_id=body.version_id,
            )
        )
    except StalePinsError as error:
        raise LocalizedHTTPException(
            409, SCHEDULING_ERRORS, "move_source_unavailable"
        ) from error


class MoveRequest(BaseModel):
    """One whole displayed session and its proposed start time."""

    model_config = ConfigDict(extra="forbid")

    task_id: Short
    source_start: AwareDatetime
    source_end: AwareDatetime
    target_start: AwareDatetime
    confirm: bool = False

    @field_validator("source_start", "source_end", "target_start")
    @classmethod
    def normalize_time(cls, value: datetime) -> datetime:
        """Normalize all move timestamps before comparing times or durations."""
        try:
            return as_utc(value)
        except OverflowError as error:
            raise ValueError("The timestamp is outside the supported range.") from error


@dataclass(frozen=True)
class MovePreview:
    """Conflicts with the proposed move, or the draft created on confirmation."""

    conflicts: tuple[ViolationCode, ...] = ()
    draft: SchedulePreview | None = None


@router.post("/versions/{version_id}/move")
def move_session(version_id: str, body: MoveRequest, ctx: Planning) -> MovePreview:
    """Validate a single manual move and save it only when confirmed."""
    previous = current_version(ctx.owner, version_id, ctx.store)
    source = Session(body.task_id, body.source_start, body.source_end)
    if source.start < ctx.now or source not in session_blocks(previous.sessions):
        raise LocalizedHTTPException(409, SCHEDULING_ERRORS, "move_source_unavailable")
    if body.target_start == source.start:
        raise LocalizedHTTPException(422, SCHEDULING_ERRORS, "move_same_time")

    anchor = PreviewRequest(
        start_date=previous.request.start_date,
        timezone=previous.request.timezone,
        allow_rest_once=previous.request.rest_allowed_once,
    )
    solved = SolvedInputs(
        planning_inputs(ctx.owner),
        ctx.store.constraints(ctx.owner),
        ctx.store.pins(ctx.owner, ctx.now),
    )
    plan = replan_from(ctx.owner, previous, solved, anchor, ctx.now)
    request = plan.adapted.request
    if (
        body.target_start < request.window_start
        or body.target_start > request.window_end - (source.end - source.start)
    ):
        return MovePreview((ViolationCode.OUTSIDE_WINDOW,))

    offset = body.target_start - source.start
    candidate = tuple(
        sorted(
            (
                replace(block, start=block.start + offset, end=block.end + offset)
                if block.task_id == source.task_id
                and source.start <= block.start < source.end
                else block
                for block in normalize_future_sessions(previous.sessions, request.now)
            ),
            key=lambda block: (block.start, block.task_id),
        )
    )
    shortfalls = task_shortfalls(request, candidate) if previous.triage else ()
    issues = validate_schedule(request, candidate, partial=bool(shortfalls))
    if issues:
        return MovePreview(tuple(dict.fromkeys(issue.code for issue in issues)))
    if not body.confirm:
        return MovePreview()

    result = SolveResult(
        SolveStatus.TRIAGE if shortfalls else SolveStatus.FEASIBLE,
        "MANUAL_MOVE",
        candidate,
        shortfalls=shortfalls,
    )
    changes = plan_changes(previous.sessions, candidate, request.now)
    moved = ReplanResult(result, request.completed_sessions, changes)
    return MovePreview(draft=_draft_response(plan.adapted, solved, ctx, moved).preview)


class SlotOptionsRequest(BaseModel):
    """Find alternatives for a displayed session or a stored missed check-in."""

    model_config = ConfigDict(extra="forbid")

    task_id: Short
    start: AwareDatetime
    recover: bool = False
    target: AwareDatetime | None = None
    target_end: AwareDatetime | None = None
    relocated_to: AwareDatetime | None = None


@dataclass(frozen=True)
class SlotOptionsResponse:
    """Read-only alternatives or the draft saved after a choice."""

    options: tuple[SlotOption, ...] = ()
    draft: SchedulePreview | None = None


@router.post("/versions/{version_id}/slot-options")
def choose_slot(
    version_id: str, body: SlotOptionsRequest, ctx: Planning
) -> SlotOptionsResponse:
    """Find or confirm a validated new time for one study session."""
    load_version = _owned_version if body.recover else current_version
    previous = load_version(ctx.owner, version_id, ctx.store)
    try:
        start = as_utc(body.start)
        target = as_utc(body.target) if body.target is not None else None
        target_end = as_utc(body.target_end) if body.target_end is not None else None
        relocated_to = (
            as_utc(body.relocated_to) if body.relocated_to is not None else None
        )
    except (OverflowError, ValueError) as error:
        raise LocalizedHTTPException(
            422, SCHEDULING_ERRORS, "bad_session_start"
        ) from error
    source = next(
        (
            block
            for block in session_blocks(previous.sessions)
            if block.task_id == body.task_id and block.start == start
        ),
        None,
    )
    if source is None:
        raise LocalizedHTTPException(422, SCHEDULING_ERRORS, "session_not_in_plan")
    if body.recover:
        latest = ctx.store.latest_approved(ctx.owner)
        if (
            source.end > ctx.now
            or latest is None
            or latest.version_id != version_id
            or not any(
                checkin.task_id == source.task_id
                and checkin.start == source.start
                and checkin.outcome == "missed"
                for checkin in ctx.store.checkins(ctx.owner, version_id)
            )
        ):
            raise LocalizedHTTPException(409, SCHEDULING_ERRORS, "recovery_unavailable")
    elif source.start < ctx.now:
        raise LocalizedHTTPException(409, SCHEDULING_ERRORS, "move_source_unavailable")
    anchor = PreviewRequest(
        start_date=previous.request.start_date,
        timezone=previous.request.timezone,
        allow_rest_once=previous.request.rest_allowed_once,
    )
    solved = SolvedInputs(
        planning_inputs(ctx.owner),
        ctx.store.constraints(ctx.owner),
        ctx.store.pins(ctx.owner, ctx.now),
    )
    plan = replan_from(ctx.owner, previous, solved, anchor, ctx.now)
    request = plan.adapted.request
    with _what_if_slot(ctx.owner):
        options = slot_options(request, previous.sessions, source, recover=body.recover)
    if target is None:
        return SlotOptionsResponse(options)
    chosen = next(
        (
            option
            for option in options
            if option.session.start == target
            and option.session.end == target_end
            and (option.relocation.current.start if option.relocation else None)
            == relocated_to
        ),
        None,
    )
    if chosen is None:
        raise LocalizedHTTPException(409, SCHEDULING_ERRORS, "slot_unavailable")

    sessions = option_sessions(previous.sessions, source, chosen, request.now)
    shortfalls = task_shortfalls(request, sessions)
    result = SolveResult(
        SolveStatus.TRIAGE if shortfalls else SolveStatus.FEASIBLE,
        "SLOT_CHOICE",
        sessions,
        shortfalls=shortfalls,
    )
    changes = plan_changes(previous.sessions, sessions, request.now)
    outcome = ReplanResult(result, request.completed_sessions, changes)
    return SlotOptionsResponse(
        draft=_draft_response(plan.adapted, solved, ctx, outcome).preview
    )


class ConstraintsRecord(StudentConstraints):
    """Limits plus the revision they were saved at (``/constraints``).

    ``revision`` is 0 until the first save. A PUT that carries it is refused
    with 409 when another tab saved since; omitting it replaces the limits
    unconditionally.
    """

    revision: int | None = Field(default=None, ge=0)


def limits_after(
    body: ConstraintsRecord, current: StudentConstraints
) -> StudentConstraints:
    """Return the limits ``PUT /constraints`` would save for ``body``.

    The body replaces the limits; the rest rules stay as saved unless the body
    names them. Shared with the what-if preview so both apply one rule.
    """
    limits = StudentConstraints.model_validate(body.model_dump(exclude={"revision"}))
    if "rest" in body.model_fields_set:
        return limits
    return limits.model_copy(update={"rest": current.rest})


class RestRecord(RestSettings):
    """New rest rules and the limits revision they were edited from.

    ``revision`` works as for ``ConstraintsRecord``: given and stale, the
    save is refused with 409; omitted, the rules are replaced regardless.
    """

    revision: int | None = Field(default=None, ge=0)


def rest_after(body: RestRecord, current: StudentConstraints) -> StudentConstraints:
    """Return the limits ``PUT /constraints/rest`` would save for ``body``.

    Only the rest rules change. Shared with the what-if preview so both apply
    one rule.
    """
    rest = RestSettings.model_validate(body.model_dump(exclude={"revision"}))
    return current.model_copy(update={"rest": rest})


# Most estimates changed at once: a pace apply and its what-if preview.
MAX_EDITS = 200


class TaskEdit(BaseModel):
    """A new estimate and/or deadline for one saved assignment (a what-if edit).

    ``due`` is a naive local time in the request's ``timezone``. ``revision``
    is the one the student saw: an assignment edited since is a 409, exactly as
    when the same change is saved.
    """

    model_config = ConfigDict(extra="forbid")
    id: UUID
    minutes: int | None = Field(default=None, gt=0, le=20160)
    due: datetime | None = None
    revision: int | None = Field(default=None, ge=1)

    @field_validator("due", mode="before")
    @classmethod
    def require_time(cls, value: object) -> object:
        """Reject date-only deadlines, as when saving a task."""
        return require_time(value)

    @model_validator(mode="after")
    def require_a_change(self) -> "TaskEdit":
        """Require a new estimate or deadline.

        Raises:
            ValueError: If neither is given.
        """
        if self.minutes is None and self.due is None:
            raise ValueError("Send a new estimate or deadline to preview.")
        return self


class WhatIfRequest(BaseModel):
    """One proposed change and the planning window to see it in.

    Exactly one of ``tasks`` (new or revised assignments, as ``/confirm``
    takes them), ``edits`` (a new estimate or deadline for saved ones),
    ``limits`` (as ``PUT /constraints`` takes them) or ``rest`` (as
    ``PUT /constraints/rest`` takes them). Each is checked by the rules of the
    real save, revisions included, but none is saved.
    """

    model_config = ConfigDict(extra="forbid")
    start_date: date
    timezone: Short
    baseline_version_id: Short | None = None
    tasks: list[Task] | None = Field(default=None, min_length=1, max_length=MAX_TASKS)
    # As many as a pace apply takes: overdue work does not count toward the
    # task limit, so more than MAX_TASKS can have suggestions at once.
    edits: list[TaskEdit] | None = Field(
        default=None, min_length=1, max_length=MAX_EDITS
    )
    limits: ConstraintsRecord | None = None
    rest: RestRecord | None = None

    @model_validator(mode="after")
    def require_one_change(self) -> "WhatIfRequest":
        """Require exactly one kind of change.

        Raises:
            ValueError: If none, or more than one, is given.
        """
        given = [
            name
            for name in ("tasks", "edits", "limits", "rest")
            if getattr(self, name) is not None
        ]
        if len(given) != 1:
            raise ValueError(
                "Preview one change at a time: tasks, edits, limits or rest."
            )
        return self


@dataclass(frozen=True)
class WhatIfPreview:
    """How a proposed change would turn out. Nothing here has been saved.

    ``status`` is ``fits`` (a complete plan), ``triage`` (it does not all fit;
    ``sessions`` is the best plan the student would get by planning anyway and
    ``shortfalls`` what it leaves out), ``infeasible`` (proven not to fit, with
    no time left to work out the best plan) or ``unresolved`` (the solver could
    not tell in time).

    ``changes`` is the diff against the baseline plan, None when there
    is none (``has_baseline`` is false) or the solver gave no plan.
    ``summary`` is the calm sentence to show; ``explanation`` is the longer
    deterministic text of a preview or replan (every moved, added or removed
    session, why work is left out), or None. ``excluded_task_ids`` names
    unfinished assignments due before the planning window starts: they are
    not in the plan, and the summary says so.
    """

    status: WhatIfStatus
    summary: str
    has_baseline: bool
    start_date: date
    timezone: str
    sessions: tuple[Session, ...]
    shortfalls: tuple[TaskShortfall, ...]
    changes: PlanDiff | None
    explanation: str | None
    baseline_sessions: tuple[Session, ...]
    baseline_titles: dict[str, str]
    baseline_version_id: str | None
    preview_revision: str
    excluded_task_ids: tuple[str, ...] = ()


# What-if previews solve without saving, so nothing else limits how often one
# is asked for. Each is one solve (two when the first proves the work cannot
# fit and the best plan is then worked out), under the solver's usual time
# budget, and a workspace may have only one running at a time and the server
# only a few: a further request is told to wait instead of queueing solves.
WHAT_IF_MAX_ACTIVE = 4
_WHAT_IF_ACTIVE: set[str] = set()
_WHAT_IF_LOCK = threading.Lock()


@contextmanager
def _what_if_slot(owner: str) -> Iterator[None]:
    """Hold one of the few what-if solves the server runs at a time.

    Raises:
        HTTPException: 429 (with ``Retry-After``) when ``owner`` already has
            one running or the server is at :data:`WHAT_IF_MAX_ACTIVE`.
    """
    with _WHAT_IF_LOCK:
        if owner in _WHAT_IF_ACTIVE or len(_WHAT_IF_ACTIVE) >= WHAT_IF_MAX_ACTIVE:
            raise LocalizedHTTPException(
                429, SCHEDULING_ERRORS, "preview_busy", headers={"Retry-After": "3"}
            )
        _WHAT_IF_ACTIVE.add(owner)
    try:
        yield
    finally:
        with _WHAT_IF_LOCK:
            _WHAT_IF_ACTIVE.discard(owner)


def _proposed_inputs(body: WhatIfRequest, owner: str, store: PlanStore) -> SolvedInputs:
    """Apply the proposed change to the saved inputs in memory, saving nothing.

    Task changes run the real save's write inside a transaction that is rolled
    back (:func:`intake.api.trial_inputs`), so every rule of the save applies;
    limit changes use the save's own helpers and revision check.

    Raises:
        HTTPException: As the real save would: 404 for an unknown assignment
            to edit, 409 for an old revision or a conflict with logged work,
            and 422 for a refused deadline or too many assignments.
    """
    if body.tasks is not None:
        items = [(task, body.timezone) for task in body.tasks]
        return SolvedInputs(trial_inputs(owner, items), store.constraints(owner))
    if body.edits is not None:
        saved = {task["id"]: task for task in planning_inputs(owner)["tasks"]}
        items = []
        for edit in body.edits:
            row = saved.get(str(edit.id))
            if row is None:
                raise LocalizedHTTPException(404, SCHEDULING_ERRORS, "task_not_found")
            items.append(
                edited_task(
                    row,
                    minutes=edit.minutes,
                    due=edit.due,
                    timezone=body.timezone,
                    revision=edit.revision,
                )
            )
        return SolvedInputs(trial_inputs(owner, items), store.constraints(owner))
    current, revision = store.constraints_state(owner)
    if body.limits is not None:
        if body.limits.revision not in (None, revision):
            raise LocalizedHTTPException(409, SCHEDULING_ERRORS, "stale_limits")
        changed = limits_after(body.limits, current)
    elif body.rest is not None:
        if body.rest.revision not in (None, revision):
            raise LocalizedHTTPException(409, SCHEDULING_ERRORS, "stale_rest")
        changed = rest_after(body.rest, current)
    else:
        raise LocalizedHTTPException(422, SCHEDULING_ERRORS, "send_change")
    return SolvedInputs(planning_inputs(owner), changed)


def _solve_what_if(
    request: ScheduleRequest, previous: Sequence[Session]
) -> ReplanResult:
    """Solve for a complete plan; when it cannot fit, find the best plan anyway.

    Both solves run under the solver's usual time budget. If the second does
    not produce a plan, the first (infeasible) answer stands.
    """
    outcome = replan_schedule(request, previous_sessions=previous)
    if outcome.schedule.status != SolveStatus.INFEASIBLE:
        return outcome
    best = replan_schedule(request, previous_sessions=previous, triage=True)
    planned = (SolveStatus.FEASIBLE, SolveStatus.OPTIMAL, SolveStatus.TRIAGE)
    return best if best.schedule.status in planned else outcome


def _what_if_plan_inputs(
    body: WhatIfRequest, ctx: PlanningContext
) -> tuple[SolvedInputs, IntakeScheduleRequest, StoredPlanVersion | None]:
    window = PreviewRequest(start_date=body.start_date, timezone=body.timezone)
    owner, store, now = ctx.owner, ctx.store, ctx.now
    proposed = replace(
        _proposed_inputs(body, owner, store), pins=store.pins(owner, now)
    )
    baseline = (
        _owned_version(owner, body.baseline_version_id, store)
        if body.baseline_version_id is not None
        else store.latest_approved(owner)
    )
    if baseline is None:
        adapted = _adapt_workspace(
            proposed.inputs, window, now, proposed.constraints, logged_work(owner)
        )
        adapted = replace(adapted, request=adapted.request.with_pins(proposed.pins))
    else:
        adapted = replan_from(owner, baseline, proposed, window, now).adapted
    return proposed, adapted, baseline


@router.post("/what-if")
def what_if(body: WhatIfRequest, ctx: Planning) -> WhatIfPreview:
    """Show how a proposed change would alter the plan, without saving anything.

    Takes the saved inputs plus one change (see :class:`WhatIfRequest`),
    validates it as the real save would, and solves it as a replan of the
    selected version or the latest approved plan. The diff compares like with
    like and keeps unchanged sessions where they are. Writes no assignment,
    limit, plan version or pace row. Without a baseline the would-be plan is
    a fresh solve.

    Raises:
        HTTPException: As the real save would for an invalid change; 409 for
            calendars that need a reimport or a baseline that no longer fits;
            429 while another preview of this workspace is running.
    """
    with _what_if_slot(ctx.owner):
        proposed, adapted, baseline = _what_if_plan_inputs(body, ctx)
        previous = baseline.sessions if baseline is not None else ()
        try:
            outcome = _solve_what_if(adapted.request, previous)
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        # Explaining an infeasible result can itself run a short solve, so it
        # happens while the slot is still held.
        return _what_if_response(adapted, proposed, outcome, baseline, ctx.lang)


def _what_if_response(
    adapted: IntakeScheduleRequest,
    proposed: SolvedInputs,
    outcome: ReplanResult,
    baseline: StoredPlanVersion | None,
    lang: Lang = "en",
) -> WhatIfPreview:
    """Describe a solved what-if: status, summary, diff and explanation.

    Unfinished work due before the planning window is not in the plan, so it is
    named instead of being implied to be on time. The text is in ``lang``.
    """
    result = outcome.schedule
    inputs = proposed.inputs
    names = {task["id"]: task["title"] for task in inputs["tasks"]}
    open_work = {task["id"] for task in inputs["tasks"] if task["minutes"] > 0}
    excluded = tuple(i for i in adapted.excluded_task_ids if i in open_work)
    status = what_if_status(result.status)
    changes = outcome.changes if baseline is not None else None
    summary = what_if_summary(
        WhatIfFacts(
            status,
            changes,
            adapted.request.timezone,
            names,
            result.shortfalls,
            result.sessions,
            has_baseline=baseline is not None,
            baseline_was_short=baseline is not None and baseline.triage,
            excluded=excluded,
        ),
        lang=lang,
    )
    before = (
        tuple(
            sorted(
                normalize_future_sessions(baseline.sessions, adapted.request.now),
                key=lambda session: (session.start, session.task_id),
            )
        )
        if baseline is not None
        else ()
    )
    lines = (
        explain_changes(changes, adapted.request, names, lang=lang)
        if changes is not None
        else []
    )
    return WhatIfPreview(
        status,
        summary,
        baseline is not None,
        adapted.request.start_date,
        adapted.request.timezone,
        result.sessions,
        result.shortfalls,
        changes,
        _explanation(adapted, result, lines, names, lang),
        baseline_sessions=before,
        baseline_titles=dict(baseline.titles) if baseline is not None else {},
        baseline_version_id=baseline.version_id if baseline is not None else None,
        preview_revision=proposed.revision,
        excluded_task_ids=excluded,
    )


class PreviewSlot(BaseModel):
    """One half-hour from the proposed plan, validated again on save."""

    model_config = ConfigDict(extra="forbid")
    task_id: Short
    start: AwareDatetime
    end: AwareDatetime


class KeepLimitsPreview(BaseModel):
    """Apply limits together with the exact schedule shown for those limits."""

    model_config = ConfigDict(extra="forbid")
    start_date: date
    timezone: Short
    baseline_version_id: Short | None = None
    limits: ConstraintsRecord
    preview_revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    status: Literal["fits", "triage"]
    # Allow the two extra half-hours on a local clock-change day.
    sessions: list[PreviewSlot] = Field(max_length=WINDOW_DAYS * 50)


@router.post("/what-if/apply-limits")
def keep_limits_preview(body: KeepLimitsPreview, ctx: Planning) -> SchedulePreview:
    """Revalidate the chosen sessions and save them with the limits as a draft."""
    revision = body.limits.revision
    if revision is None:
        raise LocalizedHTTPException(409, SCHEDULING_ERRORS, "stale_limits")
    change = WhatIfRequest(
        start_date=body.start_date,
        timezone=body.timezone,
        baseline_version_id=body.baseline_version_id,
        limits=body.limits,
    )
    solved, adapted, baseline = _what_if_plan_inputs(change, ctx)
    if body.preview_revision != solved.revision:
        raise LocalizedHTTPException(409, SCHEDULING_ERRORS, "preview_expired")
    try:
        sessions = tuple(
            sorted(
                (
                    Session(slot.task_id, as_utc(slot.start), as_utc(slot.end))
                    for slot in body.sessions
                ),
                key=lambda slot: (slot.start, slot.task_id),
            )
        )
    except (OverflowError, ValueError) as error:
        raise LocalizedHTTPException(
            409, SCHEDULING_ERRORS, "preview_expired"
        ) from error
    request = adapted.request
    shortfalls = task_shortfalls(request, sessions) if body.status == "triage" else ()
    if validate_schedule(request, sessions, partial=bool(shortfalls)):
        raise LocalizedHTTPException(409, SCHEDULING_ERRORS, "preview_expired")

    result = SolveResult(
        SolveStatus.TRIAGE if shortfalls else SolveStatus.FEASIBLE,
        "WHAT_IF_PREVIEW",
        sessions,
        shortfalls=shortfalls,
    )
    previous = baseline.sessions if baseline is not None else ()
    changes = plan_changes(previous, sessions, request.now)
    outcome = ReplanResult(result, request.completed_sessions, changes)
    try:
        return _draft_response(
            adapted, solved, ctx, outcome, limits_revision=revision
        ).preview
    except StaleConstraintsError:
        raise LocalizedHTTPException(409, SCHEDULING_ERRORS, "stale_limits") from None


class LinkPreviewRequest(BaseModel):
    """Try adding one prerequisite link to the displayed plan."""

    model_config = ConfigDict(extra="forbid")
    earlier: UUID
    later: UUID


class LinkConfirmation(LinkPreviewRequest):
    """Confirm the step link and the inputs used to preview it."""

    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    status: Literal["fits", "triage"]


@dataclass(frozen=True)
class LinkPreview:
    """A read-only preview and the revision required to apply it."""

    preview: WhatIfPreview
    revision: str


@dataclass(frozen=True)
class _LinkPlan:
    plan: ReplanInputs
    update: TaskUpdate
    revision: str
    input_revision: str


def _link_plan(
    version_id: str, body: LinkPreviewRequest, ctx: PlanningContext
) -> _LinkPlan:
    previous = _owned_version(ctx.owner, version_id, ctx.store)
    with intake_database() as db:
        db.execute("BEGIN")
        inputs = read_planning_inputs(db, ctx.owner)
        work = _read_logged_work(db, ctx.owner)
    earlier, later = str(body.earlier), str(body.later)
    tasks = {task["id"]: task for task in inputs["tasks"]}
    if earlier not in tasks or later not in tasks:
        raise LocalizedHTTPException(404, SCHEDULING_ERRORS, "task_not_found")
    graph = {key: set(task["prerequisites"]) for key, task in tasks.items()}
    graph[later].add(earlier)
    try:
        stages.check_graph(graph, graph.keys())
    except stages.LinkError as error:
        raise LocalizedHTTPException(422, SCHEDULING_ERRORS, "link_cycle") from error
    prerequisites = sorted(graph[later])
    if len(prerequisites) > stages.MAX_PREREQUISITES:
        raise LocalizedHTTPException(422, SCHEDULING_ERRORS, "link_limit")
    update = TaskUpdate(
        prerequisites=[UUID(key) for key in prerequisites],
        revision=tasks[later]["revision"],
    )
    constraints = ctx.store.constraints(ctx.owner)
    before = _input_revision(inputs, constraints)
    inputs["tasks"] = [
        {**task, "prerequisites": prerequisites} if task["id"] == later else task
        for task in inputs["tasks"]
    ]
    window = PreviewRequest(
        start_date=previous.request.start_date,
        timezone=previous.request.timezone,
    )
    solved = SolvedInputs(inputs, constraints, ctx.store.pins(ctx.owner, ctx.now), work)
    plan = replan_from(ctx.owner, previous, solved, window, ctx.now)
    request = plan.adapted.request
    revision = sha256(
        repr(
            (
                version_id,
                earlier,
                later,
                before,
                solved.pins,
                update.revision,
                request.free_block_starts(),
                tuple(request.daily_capacity()),
            )
        ).encode()
    ).hexdigest()
    return _LinkPlan(plan, update, revision, before)


@router.post("/versions/{version_id}/preview-link")
def preview_link(
    version_id: str, body: LinkPreviewRequest, ctx: Planning
) -> LinkPreview:
    """Preview a new order with current inputs and pins, without saving it."""
    with _what_if_slot(ctx.owner):
        link = _link_plan(version_id, body, ctx)
        plan = link.plan
        outcome = _solve_what_if(plan.adapted.request, plan.previous.sessions)
        preview = _what_if_response(
            plan.adapted, plan.solved, outcome, plan.previous, ctx.lang
        )
        return LinkPreview(preview, link.revision)


@router.post("/versions/{version_id}/apply-link")
def apply_link(
    version_id: str, body: LinkConfirmation, ctx: Planning
) -> Literal["fits", "triage"]:
    """Save the link once the student confirms a still-current preview."""
    with _what_if_slot(ctx.owner):
        link = _link_plan(version_id, body, ctx)
        if link.revision != body.revision:
            raise LocalizedHTTPException(409, SCHEDULING_ERRORS, "stale_link")
        plan = link.plan
        outcome = _solve_what_if(plan.adapted.request, plan.previous.sessions)
        if what_if_status(outcome.schedule.status) != body.status:
            raise LocalizedHTTPException(409, SCHEDULING_ERRORS, "stale_link")
        # As in check-ins, take the plan store's write lock before intake's.
        with (
            ctx.store.hold_planning_controls(ctx.owner, ctx.now) as (constraints, pins),
            intake_database() as db,
        ):
            db.execute("BEGIN IMMEDIATE")
            if (
                pins != plan.solved.pins
                or constraints != plan.solved.constraints
                or _input_revision(read_planning_inputs(db, ctx.owner), constraints)
                != link.input_revision
                or _read_logged_work(db, ctx.owner) != plan.solved.work_entries
            ):
                raise LocalizedHTTPException(409, SCHEDULING_ERRORS, "stale_link")
            write_task_links(db, body.later, link.update, ctx.owner)
        return body.status


@router.post("/versions/{version_id}/approve")
def approve_version(
    version_id: str, owner: Owner, now: PlanningTime, store: PlanStorage
) -> ApprovalReceipt:
    """Explicitly approve the exact validated draft in this workspace."""
    plan = current_version(owner, version_id, store)
    if plan.approved_at is None and any(
        session.start < now for session in plan.sessions
    ):
        raise LocalizedHTTPException(409, SCHEDULING_ERRORS, "draft_started")
    try:
        approved = store.approve(owner, version_id, now)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except StalePinsError as error:
        raise LocalizedHTTPException(409, SCHEDULING_ERRORS, "pins_changed") from error
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    # A successful approval returns the stored or newly recorded timestamp.
    return ApprovalReceipt(approved.version_id, cast("datetime", approved.approved_at))


# A focus session may begin a little before its planned start (the UI offers
# "Start session" this early), so a check-in is accepted from then on.
EARLY_CHECK_IN = timedelta(minutes=15)


class CheckInRequest(BaseModel):
    """How one planned session went; ``minutes`` only for ``partly``.

    ``actual_minutes`` comes from the focus timer: the minutes it measured
    (pauses excluded). It is optional, only for ``done`` and ``partly``, and
    is stored for pace learning without changing the work logged.
    """

    model_config = ConfigDict(extra="forbid")
    task_id: Short
    start: AwareDatetime
    outcome: Outcome
    minutes: int | None = Field(default=None, gt=0, le=24 * 60)
    actual_minutes: int | None = Field(default=None, gt=0, le=24 * 60)


@dataclass(frozen=True)
class CheckInReceipt:
    """The stored check-in plus what the tap changed.

    ``already_recorded`` marks a repeat tap or retry: nothing new was logged and
    the original answer is returned. ``superseded`` marks a check-in on a
    version that is no longer the latest approval; the work was still logged
    but the client should not offer a replan from it. ``actual_minutes`` is
    the focus timer's real minutes stored with the first answer, or ``None``.
    """

    session_id: str
    task_id: str
    start: datetime
    end: datetime
    outcome: Outcome
    logged_minutes: int
    actual_minutes: int | None
    already_recorded: bool
    superseded: bool


@router.post("/versions/{version_id}/checkins")
def check_in_session(
    version_id: str,
    body: CheckInRequest,
    owner: Owner,
    now: PlanningTime,
    store: PlanStorage,
) -> CheckInReceipt:
    """Record how a finished session went, logging completed work once.

    Check-ins are idempotent per session and approved version: the first one
    wins. They are accepted on any approved version, not only the latest,
    because the student really did the work (or not) under that plan: work is
    logged, and the receipt says ``superseded`` so no replan is offered from a
    stale plan. A draft that was never approved is refused (409), as is a
    session more than ``EARLY_CHECK_IN`` from its start (409); after that it
    is accepted before its planned end, which is how the focus timer's "I'm
    done" checks in. Raises
    422 when the session is not in the plan, ``minutes`` does not fit the
    outcome and session length, or ``actual_minutes`` comes with ``missed``.
    The timer's ``actual_minutes`` is stored with the check-in (first answer
    wins) and never logged as work, so progress stays capped at the estimate.
    """
    plan = _owned_version(owner, version_id, store)
    if plan.approved_at is None:
        raise LocalizedHTTPException(409, SCHEDULING_ERRORS, "approve_to_check_in")
    try:
        start = as_utc(body.start)
    except (ValueError, OverflowError) as error:
        raise LocalizedHTTPException(
            422, SCHEDULING_ERRORS, "bad_session_start"
        ) from error
    block = next(
        (
            b
            for b in session_blocks(plan.sessions)
            if b.task_id == body.task_id and b.start == start
        ),
        None,
    )
    if block is None:
        raise LocalizedHTTPException(422, SCHEDULING_ERRORS, "session_not_in_plan")
    if block.start - EARLY_CHECK_IN > now:
        raise LocalizedHTTPException(409, SCHEDULING_ERRORS, "session_not_started")
    length = int((block.end - block.start).total_seconds() // 60)
    planned = {"done": length, "partly": body.minutes, "missed": 0}[body.outcome]
    if body.outcome == "partly" and (body.minutes is None or body.minutes > length):
        raise LocalizedHTTPException(
            422, SCHEDULING_ERRORS, "partial_minutes", length=length
        )
    if body.outcome != "partly" and body.minutes is not None:
        raise LocalizedHTTPException(422, SCHEDULING_ERRORS, "minutes_partly_only")
    if body.outcome == "missed" and body.actual_minutes is not None:
        raise LocalizedHTTPException(422, SCHEDULING_ERRORS, "timed_minutes_done_only")
    # Work belongs to the local day(s) it was planned on, in the plan's zone.
    # A session over local midnight is split so each day's study limit is
    # charged for its own share. The block comes from the stored plan, never
    # the client.
    pieces = split_by_local_day(block.start, planned or 0, plan.request.timezone)
    for at, _ in pieces:
        check_recorded(at, (block.start, block.end))
    session_id = session_id_for(block.task_id, block.start)
    entry_id = str(uuid5(NAMESPACE_URL, f"checkin:{owner}:{version_id}:{session_id}"))
    checkin = CheckIn(
        session_id,
        block.task_id,
        block.start,
        block.end,
        body.outcome,
        0,
        body.actual_minutes,
    )

    # Every local day the session touches, whatever this answer's minutes.
    days = split_by_local_day(block.start, length, plan.request.timezone)

    def log_pieces() -> int:
        """Log each local day's share once and return the minutes logged in all.

        A session within one day logs under the session's own entry id. A
        session over midnight logs each day's share under an id derived from
        that id and the day's place in the session, chosen by the session and
        never by this answer's minutes, so a retry after a stop (even with
        other "partly" minutes) finds every day it already logged and keeps
        that first share; only days not yet logged take this answer's share.
        An entry under the session's own id there was left by a release that
        stamped the whole session on its start day (or logged a share that
        fell on that day alone): that total is kept, with nothing added.
        """
        if len(days) == 1:
            return log_work_capped(
                owner, block.task_id, entry_id, planned or 0, recorded=days[0][0]
            )
        earlier = log_work_capped(owner, block.task_id, entry_id, 0)
        if earlier:
            return earlier
        shares = dict(enumerate(minutes for _, minutes in pieces))
        return sum(
            log_work_capped(
                owner,
                block.task_id,
                str(uuid5(NAMESPACE_URL, f"{entry_id}:{index}")),
                shares.get(index, 0),
                recorded=at,
            )
            for index, (at, _) in enumerate(days)
        )

    try:
        stored, existed = store.record_checkin(
            owner, version_id, checkin, log_work=log_pieces, recorded_at=now
        )
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    latest = store.latest_approved(owner)
    return CheckInReceipt(
        stored.session_id,
        stored.task_id,
        stored.start,
        stored.end,
        stored.outcome,
        stored.logged_minutes,
        stored.actual_minutes,
        already_recorded=existed,
        superseded=latest is None or latest.version_id != version_id,
    )


@router.get("/versions/latest-approved")
def restore_approval(
    owner: Owner, store: PlanStorage, response: Response, lang: RequestLanguage
) -> LatestApproval:
    """Restore the last approval as a workspace-scoped snapshot for review or replan.

    The invalid reason and a triage plan's explanation are written in ``lang``.
    """
    response.headers["Cache-Control"] = "private, no-store"
    plan = store.latest_approved(owner)
    if plan is None:
        return LatestApproval(None)
    titles = dict(plan.titles)
    if validate_schedule(plan.request, plan.sessions, partial=plan.triage):
        # Answering 409 would block restoring the approval on every page load,
        # so the plan is returned flagged and the UI asks the student to replan.
        return LatestApproval(
            ApprovedSchedule(
                version_id=plan.version_id,
                approved_at=cast("datetime", plan.approved_at),
                start_date=plan.request.start_date,
                timezone=plan.request.timezone,
                sessions=plan.sessions,
                titles=titles,
                inputs_changed=True,
                checkins=tuple(store.checkins(owner, plan.version_id)),
                valid=False,
                invalid_reason=SCHEDULING_ERRORS.text(lang, "invalid_approval"),
            )
        )
    shortfalls = task_shortfalls(plan.request, plan.sessions) if plan.triage else ()
    return LatestApproval(
        ApprovedSchedule(
            version_id=plan.version_id,
            approved_at=cast("datetime", plan.approved_at),
            start_date=plan.request.start_date,
            timezone=plan.request.timezone,
            sessions=plan.sessions,
            titles=titles,
            inputs_changed=plan.input_revision != _plan_revision(owner, plan, store),
            checkins=tuple(store.checkins(owner, plan.version_id)),
            shortfalls=shortfalls,
            explanation=(
                explain_triage(plan.request, shortfalls, titles, lang=lang)
                if shortfalls
                else None
            ),
        )
    )


@router.get("/versions/{version_id}/calendar.ics", response_class=Response)
def download_calendar(
    version_id: str, owner: Owner, store: PlanStorage, request: Request
) -> Response:
    """Download the latest approved version while its source inputs agree.

    The calendar text is in the language the UI sent (``X-Chat-Language``),
    else the workspace's saved language.
    """
    plan = current_version(owner, version_id, store)
    if plan.approved_at is None:
        raise LocalizedHTTPException(409, SCHEDULING_ERRORS, "approve_to_download")
    latest = store.latest_approved(owner)
    if latest is None or latest.version_id != plan.version_id:
        raise LocalizedHTTPException(409, SCHEDULING_ERRORS, "download_latest")
    try:
        calendar = export_plan_ics(
            latest,
            owner=owner,
            version_id=version_id,
            reminder_minutes=store.reminder_minutes(owner),
            lang=explicit_language(request.headers.get(LANGUAGE_HEADER))
            or store.language(owner),
        )
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    return Response(
        calendar,
        media_type="text/calendar",
        headers={
            "Content-Disposition": 'attachment; filename="deadline-rescue.ics"',
            "Cache-Control": "private, no-store",
        },
    )


# --- Calendar subscription feed ------------------------------------------------
# A student subscribes once in Google, Apple or Outlook Calendar. The URL holds
# an unguessable token, so the read route needs no cookie (calendar apps cannot
# send one). Creating and revoking the link are ordinary owner-scoped writes.

CSRF_HEADER = "X-Requested-With"
CSRF_VALUE = "deadline-rescue"
# Calendar apps are asked to poll hourly; shared caches must never keep a copy,
# and clients revalidate with the ETag so revocation takes effect at once.
FEED_CACHE_CONTROL = "private, no-cache"
# Sent on every answer from the public route, including errors.
FEED_HEADERS = {
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow",
    "X-Content-Type-Options": "nosniff",
}
_FEED_LIMITER = FeedRateLimiter()


def feed_limiter() -> FeedRateLimiter:
    """Provide the process-wide limiter for the public feed route."""
    return _FEED_LIMITER


FeedLimits = Annotated[FeedRateLimiter, Depends(feed_limiter)]


def require_csrf_header(request: Request) -> None:
    """Refuse a feed write that lacks the app's own ``X-Requested-With`` header.

    A cross-site form or fetch cannot add the header without a CORS preflight,
    which this app never grants. It is required outright (not only when the
    browser marks the request cross-site) because these writes create or
    destroy a credential.
    """
    if request.headers.get(CSRF_HEADER) != CSRF_VALUE:
        raise LocalizedHTTPException(403, SCHEDULING_ERRORS, "csrf")


@router.get("/feed")
def feed_status(
    owner: Owner, store: PlanStorage, response: Response
) -> dict[str, bool | str]:
    """Say whether a feed link exists. The token is never returned again."""
    response.headers["Cache-Control"] = "private, no-store"
    created = store.feed_created(owner)
    if created is None:
        return {"active": False}
    return {"active": True, "created_at": created.isoformat()}


@router.post("/feed", status_code=201, dependencies=[Depends(require_csrf_header)])
def create_feed(
    owner: Owner,
    store: PlanStorage,
    now: PlanningTime,
    response: Response,
    limits: FeedLimits,
) -> dict[str, str]:
    """Create the feed link, or replace it (which revokes the old one).

    The response is the only time the token is shown; the server keeps its
    SHA-256 digest. The URL is relative: the page adds its own origin.
    """
    response.headers["Cache-Control"] = "private, no-store"
    wait = limits.creations.hit(hash_token(owner))
    if wait is not None:
        raise LocalizedHTTPException(
            429, SCHEDULING_ERRORS, "feed_too_many", headers={"Retry-After": str(wait)}
        )
    token = new_token()
    store.set_feed(owner, hash_token(token), now)
    return {"url": f"{FEED_PATH}/{token}.ics", "created_at": now.isoformat()}


@router.delete("/feed", status_code=204, dependencies=[Depends(require_csrf_header)])
def revoke_feed(owner: Owner, store: PlanStorage) -> None:
    """Turn the feed off. Repeating it is harmless."""
    store.clear_feed(owner)


def _feed_error(status: int, headers: dict[str, str] | None = None) -> Response:
    """A plain-text answer that says nothing about why, with the feed headers."""
    text = {404: "Not Found", 429: "Too Many Requests", 503: "Unavailable"}[status]
    return PlainTextResponse(
        text + "\n",
        status,
        headers={**FEED_HEADERS, "Cache-Control": "no-store", **(headers or {})},
    )


def _feed_access(
    limits: FeedRateLimiter, digest: str, owner: str | None
) -> str | Response:
    """The owner to serve, or the 404 or 429 that refuses the request.

    Guessers share one budget that real subscribers never draw on. A real
    token is charged to its own window only once it matched a feed, so junk
    tokens cannot evict that window from the bounded table and reset it.
    """
    if owner is None:
        wait = limits.unknown.hit()
        return _feed_error(404) if wait is None else _rate_limited(wait)
    wait = limits.check(digest) or limits.overall.hit()
    return owner if wait is None else _rate_limited(wait)


def _rate_limited(wait: int) -> Response:
    """A 429 telling the client how many seconds to wait."""
    return _feed_error(429, {"Retry-After": str(wait)})


def _etag_matches(header: str | None, etag: str) -> bool:
    """Whether an ``If-None-Match`` header lists ``etag`` (weak match, or ``*``)."""
    if header is None:
        return False
    candidates = {part.strip().removeprefix("W/") for part in header.split(",")}
    return "*" in candidates or etag in candidates


@router.api_route("/feed/{token}.ics", methods=["GET", "HEAD"], response_class=Response)
def read_feed(
    token: str, request: Request, store: PlanStorage, limits: FeedLimits
) -> Response:
    """Serve an owner's latest approved plan to a calendar app, without sign-in.

    Only the token in the URL authorizes it. Unknown, malformed and revoked
    tokens all answer the same plain 404. The body is the latest approved
    plan's events and nothing else, and it keeps being served after the
    student's inputs change (the plan stays approved until they approve a new
    one). With no approval yet it is a valid empty calendar.
    """
    digest = hash_token(token)
    try:
        owner = store.feed_owner(digest) if is_well_formed(token) else None
        granted = _feed_access(limits, digest, owner)
        if isinstance(granted, Response):
            return granted
        # The setting is read per request, so a change reaches the calendar app
        # on its next refresh.
        body = export_feed_ics(
            store.latest_approved_strict(granted),
            owner=granted,
            reminder_minutes=store.reminder_minutes(granted),
            # No header from a calendar app: the saved UI language decides.
            lang=store.language(granted),
        )
    except sqlite3.Error:
        logger.exception("The feed store could not be read.")
        return _feed_error(503, {"Retry-After": "60"})
    except ValueError:
        # Covers a plan that fails validation and one that no longer decodes.
        # Never log the owner or token. Answering with an error keeps what the
        # subscriber's app already has, instead of emptying their calendar or
        # serving an older approval.
        logger.warning("A subscribed plan could not be served.")
        return _feed_error(503, {"Retry-After": "300"})
    etag = f'"{sha256(body).hexdigest()[:32]}"'
    headers = {**FEED_HEADERS, "Cache-Control": FEED_CACHE_CONTROL, "ETag": etag}
    if _etag_matches(request.headers.get("If-None-Match"), etag):
        return Response(status_code=304, headers=headers)
    return Response(body, media_type="text/calendar", headers=headers)


@router.get("/constraints")
def read_constraints(owner: Owner, store: PlanStorage) -> ConstraintsRecord:
    """Return the limits this workspace declared, or none, with their revision."""
    current, revision = store.constraints_state(owner)
    return ConstraintsRecord(**current.model_dump(), revision=revision)


@router.put("/constraints")
def save_constraints(
    body: ConstraintsRecord, owner: Owner, store: PlanStorage
) -> ConstraintsRecord:
    """Replace this workspace's declared limits for future drafts and replans.

    Changing them alters the input fingerprint, so earlier drafts can no longer
    be approved or downloaded until the student replans. A body without
    ``rest`` keeps the saved rest rules, so an editor (or an older client)
    that only knows the limits never wipes them; ``/constraints/rest``
    changes them on their own.

    Raises:
        HTTPException: 409 when ``revision`` is given and the limits changed
            since, so a stale tab cannot silently drop the newer change.
    """
    try:
        saved, revision = store.update_constraints(
            owner,
            lambda current: limits_after(body, current),
            expected_revision=body.revision,
        )
    except StaleConstraintsError:
        raise LocalizedHTTPException(409, SCHEDULING_ERRORS, "stale_limits") from None
    return ConstraintsRecord(**saved.model_dump(), revision=revision)


@router.put("/constraints/rest")
def save_rest(body: RestRecord, owner: Owner, store: PlanStorage) -> ConstraintsRecord:
    """Replace only the rest rules (days off, meals, study times).

    The daily limit, blocked time and study hours stay as saved, read and
    written in one transaction. Returns every limit with the new revision.
    Like any limit change, this makes earlier drafts stale.

    Raises:
        HTTPException: 409 when ``revision`` is given and the limits changed
            since.
    """
    try:
        saved, revision = store.update_constraints(
            owner,
            lambda current: rest_after(body, current),
            expected_revision=body.revision,
        )
    except StaleConstraintsError:
        raise LocalizedHTTPException(409, SCHEDULING_ERRORS, "stale_rest") from None
    return ConstraintsRecord(**saved.model_dump(), revision=revision)


class ReminderRecord(BaseModel):
    """The calendar reminder lead time (``/reminders``).

    ``minutes`` is 0 (Off), 5, 10, 15 or 30. ``revision`` is 0 until the first
    save; a PUT that carries it is refused with 409 when another tab saved
    since, and omitting it saves unconditionally.
    """

    model_config = ConfigDict(extra="forbid")
    minutes: int
    revision: int | None = Field(default=None, ge=0)


@router.get("/reminders")
def read_reminders(owner: Owner, store: PlanStorage) -> ReminderRecord:
    """Return how long before a session the calendar reminds the student."""
    minutes, revision = store.reminder_state(owner)
    return ReminderRecord(minutes=minutes, revision=revision)


@router.put("/reminders")
def save_reminders(
    body: ReminderRecord, owner: Owner, store: PlanStorage
) -> ReminderRecord:
    """Save the reminder lead time. It never makes an approved plan stale.

    Raises:
        HTTPException: 422 for a lead time that is not offered; 409 when
            ``revision`` is given and the setting changed since.
    """
    if body.minutes not in REMINDER_CHOICES:
        raise LocalizedHTTPException(
            422,
            SCHEDULING_ERRORS,
            "reminder_choice",
            choices=list(REMINDER_CHOICES[1:]),
        )
    try:
        minutes, revision = store.save_reminder(
            owner, body.minutes, expected_revision=body.revision
        )
    except StaleReminderError:
        raise LocalizedHTTPException(409, SCHEDULING_ERRORS, "stale_reminder") from None
    return ReminderRecord(minutes=minutes, revision=revision)


class LanguageRecord(BaseModel):
    """The UI language kept for text written without a header (``/language``)."""

    model_config = ConfigDict(extra="forbid")
    language: Literal["en", "es"]


@router.get("/language")
def read_language(owner: Owner, store: PlanStorage) -> LanguageRecord:
    """Return the language the calendar feed and download are written in."""
    return LanguageRecord(language=store.language(owner))


@router.put("/language")
def save_language(
    body: LanguageRecord, owner: Owner, store: PlanStorage
) -> LanguageRecord:
    """Save the UI language so the calendar feed is written in it.

    The UI sends this whenever its language changes. Like the reminder lead
    time it is a preference: it never makes an approved plan stale.
    """
    return LanguageRecord(language=store.save_language(owner, body.language))


app = FastAPI(title="Deadline Rescue · Scheduling preview")
# Catalog-backed errors answer in the language the request asked for.
install_localized_errors(app)


class PaceApplyItem(BaseModel):
    """One suggestion the student accepted, as they saw it."""

    model_config = ConfigDict(extra="forbid")
    task_id: str = Field(max_length=64)
    from_minutes: int = Field(gt=0, le=20_160)
    to_minutes: int = Field(gt=0, le=20_160)
    # The task revision the student saw; see ``intake.api.StaleTask``.
    revision: int = Field(ge=1)


class PaceApply(BaseModel):
    """The suggestions to accept (``POST /pace/apply``)."""

    model_config = ConfigDict(extra="forbid")
    tasks: list[PaceApplyItem] = Field(min_length=1, max_length=MAX_EDITS)


@router.get("/pace")
def read_pace(owner: Owner, store: PlanStorage, lang: RequestLanguage) -> PaceReport:
    """Show the learned pace and optional per-task estimate suggestions."""
    return build_report(owner, store, lang=lang)


@router.post("/pace/apply", dependencies=[Depends(require_csrf_header)])
def apply_pace(
    body: PaceApply, owner: Owner, store: PlanStorage
) -> dict[str, list[str]]:
    """Accept suggestions: change those estimates, which invalidates old drafts.

    A suggestion is applied only when the task still has the ``revision`` the
    student saw and the pace still suggests the ``from_minutes`` to
    ``to_minutes`` change they saw. Otherwise nothing is written and the answer
    is 409, so the page refreshes and re-offers. The student then replans
    through the normal path, so the independent validator checks the new plan.
    """
    wanted = {
        item.task_id: (item.from_minutes, item.to_minutes, item.revision)
        for item in body.tasks
    }
    return {"applied": apply_suggestions(owner, store, wanted)}


@router.get("/recap")
def read_recap(
    ctx: Planning,
    week: date | None = None,
    tz: Annotated[str | None, Query(max_length=100)] = None,
) -> Recap:
    """Show the gentle recap of one local week (default: the current one).

    ``week`` is any date in the wanted Monday-to-Sunday week; ``tz`` is the
    student's IANA zone (default: the approved plan's). Read-only; the
    sentences are in the request's language.
    """
    try:
        return build_recap(
            ctx.owner, ctx.store, now=ctx.now, week=week, timezone=tz, lang=ctx.lang
        )
    except (KeyError, ValueError, OSError) as error:
        raise LocalizedHTTPException(422, SCHEDULING_ERRORS, "bad_timezone") from error


app.include_router(router)

# Intake writes that pace learning must see as they happen. They are served
# under /api/intake ahead of the mounted intake app, through intake's own
# body-limited route class, and call the same intake functions.
intake_hooks = APIRouter(prefix="/api/intake", route_class=BodyLimitRoute)


def _remember_pace(owner: str, store: PlanStore) -> None:
    """Record what intake holds now: new tasks' first estimates, others' totals.

    Best effort: pace learning is optional, so a plan-store failure is logged
    and never fails or blocks the intake write around it; the next read of
    the workspace or pace records the tasks instead.
    """
    try:
        store.sync_pace(owner, _pace_tasks(planning_inputs(owner)))
    except sqlite3.Error:
        logger.warning("Could not record estimates for pace learning.", exc_info=True)


@intake_hooks.post("/confirm")
def confirm_remembering_estimates(
    body: Confirmation, owner: Owner, store: PlanStorage
) -> Confirmed:
    """Save reviewed tasks through intake, remembering their first estimates.

    Pace learning compares each task's first estimate with the time it took.
    Saved tasks are recorded before the write (so an edit cannot become a
    task's first estimate) and new ones right after it, instead of waiting
    for the next read of the workspace or pace. If the process stops between
    the write and the record, the next read records them as before.
    """
    _remember_pace(owner, store)
    confirmed = intake_confirm(body, owner)
    _remember_pace(owner, store)
    return confirmed


@intake_hooks.post("/tasks/{task_id}/finish")
def finish_early(
    task_id: UUID, body: FinishRequest, owner: Owner, store: PlanStorage
) -> Finished:
    """Mark a task done early and record it for pace learning at once.

    The estimate drops to the minutes logged (see ``intake.api.finish_task``),
    so the task is a finished sample that took less than its first estimate,
    and it stays one if the student clears it before the next read.
    """
    _remember_pace(owner, store)
    finished = finish_task(owner, str(task_id), body.revision)
    _remember_pace(owner, store)
    return finished


app.include_router(intake_hooks)


class SchedulingWorkspace(PlanningInputs):
    """Workspace data with scheduling-side session pins."""

    pins: tuple[Session, ...]


@app.get("/api/intake/workspace")
def combined_workspace(
    owner: Owner, store: PlanStorage, lang: RequestLanguage, now: PlanningTime
) -> SchedulingWorkspace:
    """Show scheduling snapshots alongside any pre-integration intake history."""
    inputs = planning_inputs(owner)
    # Remember first estimates before the student can edit them.
    store.sync_pace(owner, _pace_tasks(inputs))
    versions = [_history_entry(plan, lang) for plan in store.history(owner)]
    inputs["plans"] = sorted(
        versions + inputs["plans"],
        key=lambda p: datetime.fromisoformat(p["recorded"]),
        reverse=True,
    )
    return {**inputs, "pins": store.pins(owner, now)}


def delete_workspace_data(owner: str, store: PlanStore) -> None:
    """Delete ``owner``'s scheduling data, then its intake data.

    The stores are separate SQLite files, so this is not one transaction. Each
    step is idempotent and intake goes last: if a step fails, the assignments
    are still visible and the cookie still names this workspace, so the
    student can retry and the delete picks up where it stopped.
    """
    store.delete_owner(owner)
    delete_intake_data(owner)


@app.delete("/api/intake/workspace", status_code=204)
def delete_workspace(owner: Owner, store: PlanStorage, response: Response) -> None:
    """Delete plans, approvals, limits and intake records, then expire the cookie.

    Raises:
        HTTPException: 503 if a store fails; nothing is half-hidden and a retry
            finishes the delete.
    """
    try:
        delete_workspace_data(owner, store)
    except sqlite3.Error as error:
        raise LocalizedHTTPException(503, SCHEDULING_ERRORS, "delete_failed") from error
    expire_workspace_cookie(response)


# The intake app also serves the built UI, so mount it after the preview route.
app.mount("/", intake_app)
