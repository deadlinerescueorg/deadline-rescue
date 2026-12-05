"""HTTP routes for the chat agent and the full Deadline Rescue app.

``agent.api:app`` is the complete application: the agent routes below, the
scheduling routes, and the intake routes and built UI mounted underneath.
Every route resolves its owner through the shared ``intake.api.workspace``
dependency, which this module overrides with :func:`agent.identity.resolve_owner`
in all three apps. Chat, intake, approval and export therefore act on the same
workspace: the signed-in identity when ``DEADLINE_IDENTITY_HEADER`` is set,
otherwise the browser cookie.

Chat is bring-your-own-key (:mod:`agent.byok`): each chat or key-test request
carries the student's provider, model and key in headers, and the server uses
that key for that request only. The server never reads a model key from its
environment for chat, so everything except chat works with no key at all.
"""

import logging
import os
import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Annotated, NamedTuple
from uuid import uuid4

import httpx2
from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
)
from pydantic import BaseModel, ConfigDict

from intake.api import (
    MAX_ICS_BYTES,
    MAX_PDF_BYTES,
    Owner,
    Short,
    StaleTask,
    expire_workspace_cookie,
    filename,
    planning_inputs,
    upload_bytes,
)
from intake.api import app as intake_app
from intake.calendars import CalendarError, zone
from scheduling.api import (
    PlanningTime,
    PlanStorage,
    PreviewRequest,
    SchedulePreview,
    current_version,
    delete_workspace_data,
    triage_result,
    workspace_request,
)
from scheduling.api import app as scheduling_app
from scheduling.language import (
    LocalizedHTTPException,
    RequestLanguage,
    install_localized_errors,
)
from scheduling.models import ScheduleRequest
from scheduling.plan_store import PlanStore
from scheduling.solver import SolveStatus
from scheduling.texts_errors import SCHEDULING_ERRORS
from scheduling.validation import TaskShortfall, task_shortfalls

from . import extension, identity
from .byok import (
    KEY_HEADER,
    KeyCheck,
    MissingKeyError,
    UserModelError,
    check_key,
    redact,
    user_model_settings,
)
from .byok import UserModelSettings as UserModel
from .guardrails import MAX_MESSAGE_CHARS
from .llm import ChatModel, ModelError, timeout_from_env
from .loop import TurnResult, run_turn
from .memory import ActionEntry, ActionStatus, AgentStore, ChatMessage, Proposal
from .messages import (
    LANGUAGE_HEADER,
    Lang,
    byok_error,
    choose_language,
    explicit_language,
    proposal_status,
    text,
)
from .proposals import apply_proposal
from .rest_changes import StaleRestError
from .texts_errors import AGENT_ERRORS
from .texts_rest import REST_TEXT
from .tools import Attachment, ToolContext, ToolError, refresh_plan

logger = logging.getLogger(__name__)

# Agent writes must come from the app's own pages. The UI sends this header on
# every agent request; a cross-site form or fetch cannot add it without a CORS
# preflight, which this app never grants.
CSRF_HEADER = "X-Requested-With"
CSRF_VALUE = "deadline-rescue"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
SAME_ORIGIN_FETCHES = frozenset({"same-origin", "none"})


def same_origin(request: Request) -> None:
    """Refuse agent writes that a browser marks as cross-site.

    * A request carrying ``X-Requested-With: deadline-rescue`` is accepted.
    * Otherwise a ``Sec-Fetch-Site`` other than ``same-origin`` or ``none``
      (a user-initiated request) is refused with 403 in every mode.
    * In identity mode, where a proxy login session would ride along on a
      forged request, a write must carry the header or
      ``Sec-Fetch-Site: same-origin``.

    Reads (GET, HEAD, OPTIONS) are not checked.
    """
    if request.method in SAFE_METHODS:
        return
    if request.headers.get(CSRF_HEADER) == CSRF_VALUE:
        return
    site = request.headers.get("Sec-Fetch-Site")
    if site is not None and site not in SAME_ORIGIN_FETCHES:
        raise _cross_site()
    if os.getenv(identity.IDENTITY_HEADER, "").strip() and site != "same-origin":
        raise _cross_site()


def _cross_site() -> LocalizedHTTPException:
    """The 403 for a write that may come from another site."""
    return LocalizedHTTPException(403, AGENT_ERRORS, "cross_site")


router = APIRouter(prefix="/api/agent", dependencies=[Depends(same_origin)])

# Chat turns each workspace may start, per sliding window. A turn takes up to
# MAX_STEPS (8) model steps and each step up to MAX_MODEL_RETRIES (2) retries,
# so at most 24 model calls; most turns make one or two. Every turn runs on
# the student's own key, so these protect the server (threads, time, storage)
# rather than a shared quota; a client that drops its cookie gets a fresh
# allowance, and DEADLINE_AGENT_DAILY_TURNS caps the server as a whole.
TURNS_PER_MINUTE = 6
TURNS_PER_DAY = 100
TURN_LIMITS = (
    (timedelta(minutes=1), TURNS_PER_MINUTE),
    (timedelta(days=1), TURNS_PER_DAY),
)
# Key tests each workspace may run. Each is one outbound GET, counted apart
# from chat turns so testing a key never spends the chat allowance.
KEY_CHECKS_PER_MINUTE = 5
KEY_CHECKS_PER_DAY = 30
KEY_CHECK_LIMITS = (
    (timedelta(minutes=1), KEY_CHECKS_PER_MINUTE),
    (timedelta(days=1), KEY_CHECKS_PER_DAY),
)
# Key tests across every workspace together. A client that drops its cookie
# gets a fresh per-workspace allowance, so this stops anyone using the server
# as an unlimited checker for a list of stolen keys.
SHARED_KEY_CHECKS_PER_MINUTE = 30
SHARED_KEY_CHECKS_PER_DAY = 1000
SHARED_KEY_CHECK_LIMITS = (
    (timedelta(minutes=1), SHARED_KEY_CHECKS_PER_MINUTE),
    (timedelta(days=1), SHARED_KEY_CHECKS_PER_DAY),
)
TOO_MANY_REQUESTS = 429


def shared_turn_limits() -> tuple[tuple[timedelta, int], ...]:
    """Return the server-wide daily turn cap from ``DEADLINE_AGENT_DAILY_TURNS``.

    The cap counts every workspace's turns together, so it bounds the load on
    the server however many workspaces exist. Unset, malformed or
    non-positive values mean no server-wide cap.
    """
    raw = os.getenv("DEADLINE_AGENT_DAILY_TURNS", "").strip()
    try:
        cap = int(raw)
    except ValueError:
        return ()
    return ((timedelta(days=1), cap),) if cap > 0 else ()


def agent_store() -> AgentStore:
    """Open the agent memory database selected for this app."""
    return AgentStore(Path(os.getenv("DEADLINE_AGENT_DB", "deadline-agent.sqlite3")))


def provider_transport() -> httpx2.BaseTransport | None:
    """Return the HTTP transport for provider calls (None: the real network).

    Tests override this dependency with a mock transport.
    """
    return None


Transport = Annotated[httpx2.BaseTransport | None, Depends(provider_transport)]


def user_model(request: Request) -> UserModel:
    """Read the student's provider, model and key from this request's headers.

    Raises:
        HTTPException: 400 without a key, 422 for an unknown provider or a
            malformed model or key. Details never repeat a header's value.
    """
    language = header_language(request)
    try:
        return user_model_settings(request.headers)
    except MissingKeyError as error:
        raise HTTPException(400, byok_error(language, str(error))) from None
    except UserModelError as error:
        raise HTTPException(422, byok_error(language, str(error))) from None


def header_language(request: Request) -> Lang:
    """Read the UI's explicit language setting; English when it sent none."""
    return explicit_language(request.headers.get(LANGUAGE_HEADER)) or "en"


StudentKey = Annotated[UserModel, Depends(user_model)]


def chat_model(settings: StudentKey, transport: Transport) -> ChatModel:
    """Build this request's chat client from the student's own key.

    Server environment keys (``OPENROUTER_API_KEY``, ``GEMINI_API_KEY``) are
    never read here; they exist only for the offline evaluation scripts.
    """
    return settings.chat_model(transport, timeout_from_env())


def turn_clock() -> datetime:
    """Return the wall-clock time used for rate limiting chat turns.

    It is separate from the planning clock so a frozen or shifted planning
    time cannot reset or exhaust a workspace's turn allowance.
    """
    return datetime.now(UTC)


AgentMemory = Annotated[AgentStore, Depends(agent_store)]
Model = Annotated[ChatModel, Depends(chat_model)]
TurnClock = Annotated[datetime, Depends(turn_clock)]


@dataclass(frozen=True)
class Services:
    """Server-trusted request context shared by the agent routes."""

    owner: str
    now: datetime
    plans: PlanStore
    memory: AgentStore
    clock: datetime


def services(
    owner: Owner,
    now: PlanningTime,
    plans: PlanStorage,
    memory: AgentMemory,
    clock: TurnClock,
) -> Services:
    """Bundle the workspace, clocks and stores resolved for this request.

    ``now`` is the planning clock; ``clock`` is wall-clock time for rate limits.
    """
    return Services(owner, now, plans, memory, clock)


Workspace = Annotated[Services, Depends(services)]


def _timezone(name: str) -> str:
    """Validate an IANA zone name from the client."""
    try:
        zone(name)
    except CalendarError as error:
        raise HTTPException(422, str(error)) from error
    return name


def _attachment(file: UploadFile | None) -> Attachment | None:
    """Read an optional PDF or .ics attachment within the intake size limits."""
    if file is None or not file.filename:
        return None
    name = file.filename.lower()
    if name.endswith(".pdf"):
        data = upload_bytes(file, ".pdf", MAX_PDF_BYTES)
    elif name.endswith(".ics"):
        data = upload_bytes(file, ".ics", MAX_ICS_BYTES)
    else:
        raise LocalizedHTTPException(422, AGENT_ERRORS, "attach_file")
    return Attachment(filename(file), data)


def planning_window(
    start_date: Annotated[date, Form()], timezone: Annotated[Short, Form()]
) -> PreviewRequest:
    """Read the planning window the UI submitted with a chat message."""
    return PreviewRequest(start_date=start_date, timezone=_timezone(timezone))


def chat_message(
    request: Request,
    message: Annotated[str, Form(min_length=1, max_length=MAX_MESSAGE_CHARS)],
) -> str:
    """Read the student's message, with their key redacted if they pasted it.

    A pasted key is never stored in chat history or sent on to the model. The
    key header itself is validated by :func:`user_model`.
    """
    if not message.strip():
        raise HTTPException(
            422,
            text(
                choose_language("", request.headers.get(LANGUAGE_HEADER)),
                "write_message",
            ),
        )
    return redact(message, request.headers.get(KEY_HEADER, "").strip())


class ChatInput(NamedTuple):
    """The student's message and the language of the server's own text."""

    message: str
    language: Lang


def chat_input(
    request: Request, message: Annotated[str, Depends(chat_message)]
) -> ChatInput:
    """Pair the message with the explicit language setting, else its heuristic."""
    return ChatInput(
        message, choose_language(message, request.headers.get(LANGUAGE_HEADER))
    )


@router.post("/chat")
def chat(
    ws: Workspace,
    model: Model,
    entry: Annotated[ChatInput, Depends(chat_input)],
    window: Annotated[PreviewRequest, Depends(planning_window)],
    file: Annotated[UploadFile | None, File()] = None,
) -> TurnResult:
    """Run one chat turn in the caller's workspace on the student's own key.

    Without a key the request is refused (400) before anything is stored or
    any provider is called. Turns are rate limited per workspace
    (``TURN_LIMITS``) and optionally server-wide (``shared_turn_limits``); a
    refused turn is a 429 with ``Retry-After`` and changes nothing.
    """
    message, language = entry
    ctx = ToolContext(
        owner=ws.owner,
        turn=uuid4().hex,
        now=ws.now,
        plans=ws.plans,
        memory=ws.memory,
        start_date=window.start_date,
        timezone=window.timezone,
        attachment=_attachment(file),
        language=language,
        message=message,
    )
    refused = ws.memory.admit_turn(
        ws.owner, ws.clock, TURN_LIMITS, global_limits=shared_turn_limits()
    )
    if refused is not None:
        reason = text(language, "busy_daily" if refused.shared else "too_fast")
        raise HTTPException(
            TOO_MANY_REQUESTS,
            text(language, "please_wait", reason=reason, wait=refused.wait),
            headers={"Retry-After": str(refused.wait)},
        )
    return run_turn(model, ctx, message)


class History(BaseModel):
    """Chat transcript, action log and open proposals for a page reload."""

    messages: list[ChatMessage]
    actions: list[ActionEntry]
    proposals: list[Proposal]


@router.get("/history")
def history(
    owner: Owner,
    memory: AgentMemory,
    clock: TurnClock,
    response: Response,
) -> History:
    """Return this workspace's recent agent memory.

    Proposals left ``applying`` by an apply that never finished (for example a
    crash) for longer than ``STALE_CLAIM`` are returned to pending first.
    """
    response.headers["Cache-Control"] = "private, no-store"
    memory.recover_stale_claims(owner, clock)
    return History(
        messages=memory.messages(owner),
        actions=memory.actions(owner),
        proposals=memory.proposals(owner),
    )


@router.post("/key/test")
def check_student_key(
    settings: StudentKey,
    owner: Owner,
    memory: AgentMemory,
    clock: TurnClock,
    transport: Transport,
) -> KeyCheck:
    """Check the student's key with one cheap provider call (no tokens spent).

    Answers 200 with ``ok``, ``rejected``, ``rate_limited`` or ``unavailable``
    and a plain-language message. Tests are limited per workspace
    (``KEY_CHECK_LIMITS``) and across the server (``SHARED_KEY_CHECK_LIMITS``);
    past either the answer is 429 with ``Retry-After`` and no call.
    """
    refused = memory.admit_key_check(
        owner, clock, KEY_CHECK_LIMITS, global_limits=SHARED_KEY_CHECK_LIMITS
    )
    if refused is not None:
        raise LocalizedHTTPException(
            TOO_MANY_REQUESTS,
            AGENT_ERRORS,
            "key_check_busy" if refused.shared else "key_check_fast",
            headers={"Retry-After": str(refused.wait)},
            wait=refused.wait,
        )
    return check_key(settings, transport)


class ExtensionRequest(BaseModel):
    """Which assignment to write about, and the planning window to read it in.

    Only identifiers travel from the browser. Every fact in the email (title,
    course, due date, remaining work, the conflict, the new deadline) is read
    or recomputed on the server. ``version_id`` pins the plan the student is
    looking at; without it the server plans the saved workspace itself.
    """

    model_config = ConfigDict(extra="forbid")
    task_id: Short
    version_id: Short | None = None
    start_date: date
    timezone: Short
    # The language the email is written in; omitted means the UI's language.
    language: Lang | None = None


class ExtensionDraft(BaseModel):
    """An editable email and how it was written.

    ``source`` is ``assistant`` when the student's model phrased it and every
    check passed, otherwise ``template``, with ``reason`` saying why.
    ``new_deadline`` is the date the email asks for, if the solver found one;
    ``language`` is the language the email is written in.
    """

    subject: str
    body: str
    source: extension.Source
    reason: extension.Reason | None = None
    new_deadline: str | None = None
    language: Lang = "en"


def optional_user_model(request: Request) -> UserModel | None:
    """Read the BYOK headers if a key was sent; None means no key at all.

    A key that is sent but malformed is still refused (422), exactly as for
    chat, so a typo is never silently answered with a template.
    """
    try:
        return user_model_settings(request.headers)
    except MissingKeyError:
        return None
    except UserModelError as error:
        raise HTTPException(422, str(error)) from None


def _cut_short(
    ws: Services, body: ExtensionRequest
) -> tuple[ScheduleRequest, TaskShortfall]:
    """Find the request and the shortfall for the asked-about assignment.

    A stored version must still match the saved inputs. Without one the saved
    workspace is planned with triage, which is what "Make the best plan
    anyway" does, so the shortfall is the one the student sees.
    """
    if body.version_id:
        plan = current_version(ws.owner, body.version_id[:64], ws.plans)
        request, shortfalls = plan.request, task_shortfalls(plan.request, plan.sessions)
    else:
        window = PreviewRequest(
            start_date=body.start_date, timezone=_timezone(body.timezone)
        )
        request = workspace_request(ws.owner, window, ws.now, ws.plans).request
        # The same answer the preview's at-risk ranking read (see
        # ``triage_result``), so the picker's default is never a task this
        # route calls fitting.
        result = triage_result(request)
        if result.status not in (
            SolveStatus.FEASIBLE,
            SolveStatus.OPTIMAL,
            SolveStatus.TRIAGE,
        ):
            raise LocalizedHTTPException(409, AGENT_ERRORS, "plan_unavailable")
        shortfalls = result.shortfalls
    if all(task.id != body.task_id for task in request.tasks):
        raise LocalizedHTTPException(404, AGENT_ERRORS, "not_in_window")
    short = next((s for s in shortfalls if s.task_id == body.task_id), None)
    if body.task_id in request.head_start_targets():
        # Due after the window: only a soft head start is planned, never a
        # shortfall, so the student is not at risk and has nothing to ask for.
        raise LocalizedHTTPException(409, AGENT_ERRORS, "due_after_window")
    if short is None:
        raise LocalizedHTTPException(409, AGENT_ERRORS, "fits_plan")
    return request, short


def extension_facts(
    ws: Services, body: ExtensionRequest, lang: Lang = "en"
) -> extension.Facts:
    """Assemble the facts for one email from server state only.

    ``lang`` is the language the email is written in.
    """
    request, short = _cut_short(ws, body)
    task = next(t for t in request.tasks if t.id == body.task_id)
    saved = next(
        (t for t in planning_inputs(ws.owner)["tasks"] if t["id"] == task.id), None
    )
    if saved is None:
        raise LocalizedHTTPException(404, AGENT_ERRORS, "no_longer_saved")
    return extension.Facts(
        title=extension.clean_field(saved["title"]) or extension.default_title(lang),
        course=extension.clean_field(saved["course"]),
        timezone=request.timezone,
        due=task.due,
        remaining_minutes=task.remaining_minutes,
        planned_minutes=short.planned_minutes,
        new_due=extension.suggest_deadline(request, task.id),
        capacity=extension.capacity_note(request, task),
        lang=lang,
    )


@router.post("/extension-draft")
def extension_draft(
    body: ExtensionRequest,
    ws: Workspace,
    settings: Annotated[UserModel | None, Depends(optional_user_model)],
    transport: Transport,
    ui_language: RequestLanguage,
) -> ExtensionDraft:
    """Draft an email asking the instructor for more time on one assignment.

    The email is written in ``body.language``, or in the UI's language
    (``X-Chat-Language``) when the student did not choose one.

    The server assembles the facts (:func:`extension_facts`). With the
    student's key it asks their model, with no tools, for one paragraph and
    keeps it only if :func:`agent.extension.check_paragraph` agrees with the
    facts; in every other case (no key, flagged text, no later date, a busy
    allowance, a model error, a contradiction) it fills the fixed template.
    The app never sends the email.
    """
    facts = extension_facts(ws, body, body.language or ui_language)
    paragraph: str | None = None
    reason: extension.Reason | None = None
    if settings is None:
        reason = extension.Reason.NO_KEY
    elif extension.flags(facts):
        reason = extension.Reason.FLAGGED
    elif facts.new_due is None:
        reason = extension.Reason.NO_DATE
    elif ws.memory.admit_turn(
        ws.owner, ws.clock, TURN_LIMITS, global_limits=shared_turn_limits()
    ):
        reason = extension.Reason.BUSY
    else:
        try:
            reply = settings.chat_model(transport, extension.draft_timeout()).complete(
                extension.build_prompt(facts), ()
            )
        except ModelError as error:
            reason = extension.reason_for_error(error.kind)
        else:
            paragraph = extension.check_paragraph(reply.content, facts)
            if paragraph is None:
                reason = extension.Reason.REJECTED
    subject, text = extension.subject_and_body(
        facts, paragraph or extension.template_paragraph(facts)
    )
    return ExtensionDraft(
        subject=subject,
        body=text,
        source=extension.Source.TEMPLATE
        if paragraph is None
        else extension.Source.ASSISTANT,
        reason=reason,
        new_deadline=facts.new_due_text,
        language=facts.lang,
    )


@router.delete("/history", status_code=204)
def forget(owner: Owner, memory: AgentMemory) -> Response:
    """Delete this workspace's chat, action log, decisions and proposals."""
    memory.clear(owner)
    return Response(status_code=204)


class ApplyRequest(BaseModel):
    """The planning window to replan in after applying a change."""

    model_config = ConfigDict(extra="forbid")
    start_date: date
    timezone: Short
    replan: bool = True


@dataclass(frozen=True)
class ApplyResult:
    """The settled proposal and the replanning outcome, if any."""

    proposal: Proposal
    plan: SchedulePreview | None = None
    explanation: str | None = None
    plan_error: str | None = None


def _owned(
    owner: str, proposal_id: str, memory: AgentStore, language: Lang = "en"
) -> Proposal:
    """Find one of the owner's proposals."""
    proposal = memory.proposal(owner, proposal_id[:64])
    if proposal is None:
        raise HTTPException(404, text(language, "proposal_unavailable"))
    return proposal


def _log_proposal(
    ws: Services, proposal: Proposal, status: ActionStatus, summary: str
) -> None:
    """Record what happened to a proposal in the action log."""
    ws.memory.add_action(
        ws.owner,
        ActionEntry(
            turn=proposal.turn,
            kind="proposal",
            name=proposal.kind,
            status=status,
            summary=summary,
            created=ws.now,
        ),
    )


@router.post("/proposals/{proposal_id}/apply")
def apply(
    proposal_id: str, body: ApplyRequest, ws: Workspace, request: Request
) -> ApplyResult:
    """Apply a proposal the student selected, then replan if requested.

    The proposal is claimed before its change runs, so a double-click or a
    racing dismiss cannot make it take effect twice. A failed change returns
    the proposal to pending so the student can dismiss it.
    """
    owner, memory = ws.owner, ws.memory
    lang = header_language(request)
    proposal = _owned(owner, proposal_id, memory, lang)
    window = PreviewRequest(
        start_date=body.start_date, timezone=_timezone(body.timezone)
    )
    if not memory.claim_proposal(owner, proposal.id, now=ws.clock):
        current = _owned(owner, proposal_id, memory, lang)
        raise HTTPException(409, proposal_status(lang, current.status))
    try:
        apply_proposal(owner, proposal, ws.plans)
    except StaleTask as error:
        # The task moved after the student saw this change; applying it now
        # could undo the newer edit, so retire it and let them ask again.
        memory.retire_proposal(owner, proposal.id)
        _log_proposal(ws, proposal, "error", "Not applied: the task changed.")
        raise HTTPException(409, text(lang, "task_changed")) from error
    except StaleRestError as error:
        # Rest rules were saved after the student saw this change: retire it
        # exactly like a stale task edit instead of overwriting the newer save.
        memory.retire_proposal(owner, proposal.id)
        _log_proposal(ws, proposal, "error", "Not applied: the rest rules changed.")
        raise HTTPException(409, REST_TEXT.text(lang, "rest_changed")) from error
    except (HTTPException, ValueError) as error:
        memory.release_proposal(owner, proposal.id)
        detail = error.detail if isinstance(error, HTTPException) else str(error)
        _log_proposal(ws, proposal, "error", f"Could not apply: {detail}")
        # The action log stays English; the student sees the reason in their
        # own language when it comes from a localized error.
        shown = (
            error.render(lang) if isinstance(error, LocalizedHTTPException) else detail
        )
        raise HTTPException(409, text(lang, "apply_failed", detail=shown)) from error
    except Exception:
        memory.release_proposal(owner, proposal.id)
        raise
    memory.finish_proposal(owner, proposal.id)
    _log_proposal(ws, proposal, "applied", f"Student applied: {proposal.summary}")
    memory.add_decision(owner, proposal.turn, "applied", proposal.summary, ws.now)
    settled = proposal.model_copy(update={"status": "applied"})
    if not body.replan:
        return ApplyResult(settled)
    ctx = ToolContext(
        owner=owner,
        turn=proposal.turn,
        now=ws.now,
        plans=ws.plans,
        memory=memory,
        start_date=window.start_date,
        timezone=window.timezone,
        # The replanned draft and its explanation read in the student's language.
        language=lang,
    )
    try:
        refresh_plan(ctx)
    except ToolError as error:
        # English keeps the model-facing detail it always showed; Spanish gets
        # the student's wording when the failure has one.
        shown = (error.student or error.detail) if lang == "es" else error.detail
        return ApplyResult(settled, plan_error=shown)
    except Exception:
        # The change is committed; report the replanning failure instead of a 500.
        logger.exception("Replanning after an applied proposal failed")
        return ApplyResult(settled, plan_error=AGENT_ERRORS.text(lang, "replan_failed"))
    return ApplyResult(settled, ctx.plan, ctx.explanation)


@router.post("/proposals/{proposal_id}/dismiss")
def dismiss(proposal_id: str, ws: Workspace, request: Request) -> Proposal:
    """Dismiss a pending proposal without changing anything."""
    lang = header_language(request)
    proposal = _owned(ws.owner, proposal_id, ws.memory, lang)
    if not ws.memory.dismiss_proposal(ws.owner, proposal.id):
        current = _owned(ws.owner, proposal_id, ws.memory, lang)
        raise HTTPException(409, proposal_status(lang, current.status))
    _log_proposal(ws, proposal, "dismissed", f"Student dismissed: {proposal.summary}")
    ws.memory.add_decision(
        ws.owner, proposal.turn, "dismissed", proposal.summary, ws.now
    )
    return proposal.model_copy(update={"status": "dismissed"})


app = FastAPI(title="Deadline Rescue")
install_localized_errors(app)
app.include_router(router)


@app.delete(
    "/api/intake/workspace",
    status_code=204,
    dependencies=[Depends(same_origin)],
)
def delete_workspace(
    owner: Owner, memory: AgentMemory, plans: PlanStorage, response: Response
) -> None:
    """Delete everything this workspace stored, in every store, then expire it.

    Agent memory (chat, action log, decisions, proposals) goes first, then
    scheduling (plans, approvals, limits), then intake (assignments, work,
    calendars). Chat-turn rate-limit rows (timestamps only) are kept on
    purpose: in sign-in mode the owner is stable, so deleting must not reset
    the user's turn allowance. A cookie workspace gets a new owner anyway.

    Raises:
        HTTPException: 503 if a store fails. Each step is idempotent and the
            cookie is only expired after the last one, so a retry finishes.
    """
    try:
        memory.clear(owner)
        delete_workspace_data(owner, plans)
    except sqlite3.Error as error:
        raise LocalizedHTTPException(503, SCHEDULING_ERRORS, "delete_failed") from error
    expire_workspace_cookie(response)


# Resolve every route's owner from a trusted identity header when configured.
identity.install(app, scheduling_app, intake_app)
# Scheduling mounts intake and the built UI at "/", so it must come last.
app.mount("/", scheduling_app)
