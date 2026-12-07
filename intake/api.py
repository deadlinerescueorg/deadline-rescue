"""Mount router in the team FastAPI app. The standalone app also serves the built UI.

Endpoints live under ``/api/intake`` (see ``intake/README.md`` for the table).
Confirmed tasks and busy intervals are stored per *workspace* in SQLite:

* ``intake_tasks`` - one row per (owner, candidate UUID); ``due`` is UTC ISO
  8601 and ``timezone`` records the zone the student confirmed it in.
  ``revision`` counts writes to the row; callers that carry the revision they
  saw get a 409 (:class:`StaleTask`) instead of overwriting a newer edit.
* ``intake_busy`` - half-open UTC intervals keyed by (owner, source file).
* ``intake_calendars`` - the 14-day window and zone of each imported file.
* ``intake_work`` - completed-work entries keyed by (owner, retry UUID).
* ``intake_links`` - "task comes after prerequisite" links, and
  ``intake_tasks.parent`` - the assignment a stage was split from (see
  :mod:`intake.stages`).
* ``intake_documents`` and ``intake_document_chunks`` - the full text of the
  documents assignments came from, in searchable chunks (see
  :mod:`intake.library` for when text is kept, the limits and deletion).
* ``intake_plans`` - legacy intake-only plan snapshots. Nothing writes them any
  more (scheduling keeps plan versions in its own store); they are still read
  into plan history and deleted with the workspace.

The schema is versioned with ``PRAGMA user_version`` and upgraded in place by
:func:`migrate`. ``owner`` comes from the :func:`workspace` dependency, which
the team app is expected to override with its authenticated user identifier.
"""

import json
import logging
import os
import re
import secrets
import sqlite3
from collections.abc import (
    Callable,
    Coroutine,
    Generator,
    Iterable,
    Sequence,
)
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Any, Literal, NamedTuple, NotRequired, cast
from uuid import UUID, uuid4

import httpx2
from fastapi import (
    APIRouter,
    Cookie,
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from fastapi.staticfiles import StaticFiles
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)
from starlette.types import Message

# Pydantic needs typing_extensions.TypedDict on Python < 3.12 to build
# response schemas from TypedDict return annotations.
from typing_extensions import TypedDict

from scheduling.language import (
    Catalog,
    Lang,
    LocalizedHTTPException,
    RequestLanguage,
    install_localized_errors,
    language_of,
)

from . import lexical, library, stages
from .assisted import Reading, StudentReader, read_document, reader_for
from .calendars import BusyInterval, CalendarError, busy_intervals, zone
from .documents import Candidate, DocumentError, pdf_pages
from .texts_errors import INTAKE_ERRORS
from .texts_notes import localize_note
from .weights import Weight

LOG = logging.getLogger(__name__)
# Unfinished assignments due in the future that one workspace may hold. Finished
# and past-due tasks are history and do not count, so a student is not blocked
# mid-semester by work that no longer needs planning.
MAX_TASKS = 30
# Hard ceiling on every stored task, finished or not, so history cannot grow
# without bound; "Clear finished" removes finished ones.
MAX_STORED_TASKS = 300
# The header the app's own pages send on writes (see ``require_csrf_header``).
CSRF_HEADER = "X-Requested-With"
CSRF_VALUE = "deadline-rescue"
MAX_CALENDARS = 20
MAX_PDF_BYTES = 5 * 1024 * 1024
MAX_ICS_BYTES = 1024 * 1024
# Declared request bodies above the largest upload cap plus multipart overhead
# are refused before parsing (see BodyLimitRoute).
MAX_BODY_BYTES = max(MAX_PDF_BYTES, MAX_ICS_BYTES) + 64 * 1024
COOKIE_NAME = "dr_workspace"
# The cookie is re-issued on every request, so it expires after 180 days
# without a visit rather than 180 days after it was first issued.
COOKIE_MAX_AGE = 180 * 24 * 60 * 60
# secrets.token_urlsafe(32) always yields 43 URL-safe base64 characters.
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
DATE_ONLY = re.compile(r"\s*\d{4}-\d{2}-\d{2}\s*")
# MIGRATIONS[n] upgrades a database from user_version n to n + 1. Version 0 is
# any database created before versioning; CREATE ... IF NOT EXISTS keeps that
# first step safe for databases that already have some of the tables. Append
# new steps (e.g. "ALTER TABLE ... ADD COLUMN ...") and never edit old ones.
MIGRATIONS: tuple[tuple[str, ...], ...] = (
    (
        "CREATE TABLE IF NOT EXISTS intake_tasks ("
        " owner TEXT, id TEXT, title TEXT, course TEXT, due TEXT, timezone TEXT,"
        " minutes INTEGER, priority TEXT, source TEXT, page INTEGER, excerpt TEXT,"
        " PRIMARY KEY(owner,id))",
        "CREATE TABLE IF NOT EXISTS intake_busy ("
        " owner TEXT, source TEXT, start TEXT, end TEXT,"
        " PRIMARY KEY(owner,source,start,end))",
        "CREATE TABLE IF NOT EXISTS intake_calendars ("
        " owner TEXT, source TEXT, first_day TEXT, timezone TEXT,"
        " PRIMARY KEY(owner,source))",
        "CREATE TABLE IF NOT EXISTS intake_work ("
        " owner TEXT, entry TEXT, task TEXT, minutes INTEGER, recorded TEXT,"
        " PRIMARY KEY(owner,entry))",
        "CREATE INDEX IF NOT EXISTS work_by_task ON intake_work(owner,task)",
        "CREATE TABLE IF NOT EXISTS intake_plans ("
        " version INTEGER PRIMARY KEY, owner TEXT, request TEXT, recorded TEXT,"
        " sessions TEXT, UNIQUE(owner,request))",
    ),
    (
        # Full document text (see intake.library): the id of the document an
        # assignment came from, the documents, and their searchable chunks.
        "ALTER TABLE intake_tasks ADD COLUMN document TEXT",
        "CREATE TABLE IF NOT EXISTS intake_documents ("
        " owner TEXT, id TEXT, name TEXT, course TEXT, pages INTEGER,"
        " size INTEGER, saved INTEGER, created TEXT, PRIMARY KEY(owner,id))",
        "CREATE TABLE IF NOT EXISTS intake_document_chunks ("
        " owner TEXT, document TEXT, seq INTEGER, page INTEGER, text TEXT,"
        " PRIMARY KEY(owner,document,seq))",
    ),
    (
        # Optimistic concurrency: bumped by every write to a task's fields, so
        # a write based on an older read (a pace suggestion, an agent
        # proposal, a second tab) can be refused instead of overwriting.
        "ALTER TABLE intake_tasks ADD COLUMN revision INTEGER NOT NULL DEFAULT 1",
    ),
    (
        # Staged subtasks (see intake.stages): the assignment a stage was split
        # from, and "task comes after prerequisite" links between tasks.
        "ALTER TABLE intake_tasks ADD COLUMN parent TEXT",
        "CREATE TABLE IF NOT EXISTS intake_links ("
        " owner TEXT, task TEXT, prerequisite TEXT,"
        " PRIMARY KEY(owner,task,prerequisite))",
    ),
    (
        # Revisions come from one per-owner counter that only goes up, so a
        # task deleted and saved again under the same id never repeats a
        # revision a stale tab still holds (no ABA). Seeded from what exists.
        "CREATE TABLE IF NOT EXISTS intake_revisions ("
        " owner TEXT PRIMARY KEY, last INTEGER NOT NULL)",
        "INSERT INTO intake_revisions(owner,last)"
        " SELECT owner,MAX(revision) FROM intake_tasks GROUP BY owner",
        # A real character count for listings (``size`` stays the UTF-8 byte
        # count the storage limit uses). Older rows are counted from their chunks.
        "CREATE INDEX IF NOT EXISTS intake_documents_pending"
        " ON intake_documents(saved,created)",
        "ALTER TABLE intake_documents ADD COLUMN characters INTEGER NOT NULL DEFAULT 0",
        "UPDATE intake_documents SET characters=COALESCE((SELECT SUM(LENGTH(text))"
        " FROM intake_document_chunks c WHERE c.owner=intake_documents.owner"
        " AND c.document=intake_documents.id),0)",
    ),
    (
        # The grading weights a document states (see intake.weights), kept and
        # deleted with the document so the assistant can cite them.
        "CREATE TABLE IF NOT EXISTS intake_document_weights ("
        " owner TEXT, document TEXT, seq INTEGER, category TEXT, percent REAL,"
        " quote TEXT, page INTEGER, reader TEXT,"
        " PRIMARY KEY(owner,document,seq))",
    ),
    (
        # Exam or ordinary work (see Kind). NULL, as every older row has,
        # reads as "assignment".
        "ALTER TABLE intake_tasks ADD COLUMN kind TEXT",
    ),
)
SCHEMA_VERSION = len(MIGRATIONS)
# bm25 weights for the search table's columns (id, title, course, excerpt):
# a title or course hit is stronger evidence than a word in a long excerpt.
TASK_WEIGHTS = (0.0, 3.0, 2.0, 1.0)
# One statement per intake table holding per-owner rows (DELETE /workspace).
WORKSPACE_DELETES = (
    "DELETE FROM intake_work WHERE owner=?",
    "DELETE FROM intake_links WHERE owner=?",
    "DELETE FROM intake_revisions WHERE owner=?",
    "DELETE FROM intake_tasks WHERE owner=?",
    "DELETE FROM intake_busy WHERE owner=?",
    "DELETE FROM intake_calendars WHERE owner=?",
    "DELETE FROM intake_plans WHERE owner=?",
    "DELETE FROM intake_document_chunks WHERE owner=?",
    "DELETE FROM intake_document_weights WHERE owner=?",
    "DELETE FROM intake_documents WHERE owner=?",
)
CALENDAR_DELETES = (
    "DELETE FROM intake_calendars WHERE owner=? AND source=?",
    "DELETE FROM intake_busy WHERE owner=? AND source=?",
)


class BodyLimitRoute(APIRoute):
    """Route that refuses bodies larger than :data:`MAX_BODY_BYTES`.

    FastAPI parses multipart forms (spooling files to disk) before any
    dependency runs, so the limit has to wrap the handler. A declared
    ``Content-Length`` over the cap is refused before reading; a chunked body
    without one is counted as it streams in and refused once it passes the
    cap, so it never spools more than that to disk.
    """

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        """Wrap the default handler with the ``MAX_BODY_BYTES`` check."""
        handler = super().get_route_handler()

        async def limited(request: Request) -> Response:
            length = request.headers.get("content-length", "")
            if length.isdigit() and int(length) > MAX_BODY_BYTES:
                return JSONResponse(
                    {"detail": INTAKE_ERRORS.text(language_of(request), "too_large")},
                    status_code=413,
                )
            receive = request.receive
            received = 0

            async def counted() -> Message:
                nonlocal received
                message = await receive()
                if message["type"] == "http.request":
                    received += len(message.get("body", b""))
                    if received > MAX_BODY_BYTES:
                        # FastAPI re-raises HTTPException from body parsing.
                        raise LocalizedHTTPException(413, INTAKE_ERRORS, "too_large")
                return message

            return await handler(Request(request.scope, counted))

        return limited


router = APIRouter(prefix="/api/intake", route_class=BodyLimitRoute)
Short = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
]


def utc_now() -> datetime:
    """Return the current instant; tests replace it to freeze the clock."""
    return datetime.now(UTC)


def migrate(conn: sqlite3.Connection) -> None:
    """Bring the database schema up to :data:`SCHEMA_VERSION`.

    Raises:
        RuntimeError: If the database was written by a newer release.
    """
    if conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION:
        return
    with conn:
        # Re-read under the write lock in case another process just migrated.
        conn.execute("BEGIN IMMEDIATE")
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if version > SCHEMA_VERSION:
            raise RuntimeError(
                f"Database schema version {version} is newer than this release "
                f"supports ({SCHEMA_VERSION})."
            )
        for step in MIGRATIONS[version:]:
            for statement in step:
                conn.execute(statement)
        # PRAGMA values cannot be bound parameters; SCHEMA_VERSION is an int.
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION:d}")


def next_revisions(db: sqlite3.Connection, owner: str, count: int) -> list[int]:
    """Reserve ``count`` fresh revisions from the owner's ever-increasing counter.

    Call inside a ``BEGIN IMMEDIATE`` transaction. The counter outlives the
    tasks it numbered (it is kept when a task is deleted), so a re-created task
    never lands on a revision someone already saw. ``MAX(revision)`` guards a
    row written before the counter existed.
    """
    (last,) = db.execute(
        "SELECT MAX(COALESCE((SELECT last FROM intake_revisions WHERE owner=?),0),"
        " COALESCE((SELECT MAX(revision) FROM intake_tasks WHERE owner=?),0))",
        (owner, owner),
    ).fetchone()
    db.execute(
        "INSERT INTO intake_revisions(owner,last) VALUES (?,?)"
        " ON CONFLICT(owner) DO UPDATE SET last=excluded.last",
        (owner, last + count),
    )
    return list(range(last + 1, last + count + 1))


@contextmanager
def database() -> Generator[sqlite3.Connection, None, None]:
    """Open the SQLite store (``$DEADLINE_DB``) inside a single transaction.

    The schema is migrated first. The transaction commits when the block exits
    normally and rolls back if it raises, so each request's writes are atomic.
    """
    conn = sqlite3.connect(os.getenv("DEADLINE_DB", "deadline.sqlite3"), timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        migrate(conn)
        with conn:
            yield conn
    finally:
        conn.close()


@contextmanager
def trial_database() -> Generator[sqlite3.Connection, None, None]:
    """Open the SQLite store for a trial write that is never kept.

    Used to ask "what would the saved inputs look like if this were saved?"
    with the real write's own checks. Everything written inside the block is
    rolled back when it ends, whether it ends normally or by raising, so
    nothing a caller does here can be seen by anyone else. Only the schema
    migration, which any request performs first, is committed.
    """
    conn = sqlite3.connect(os.getenv("DEADLINE_DB", "deadline.sqlite3"), timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        migrate(conn)
        yield conn
    finally:
        conn.rollback()
        conn.close()


def set_workspace_cookie(response: Response, token: str) -> None:
    """Issue or refresh the HTTP-only, same-site workspace cookie."""
    response.set_cookie(
        COOKIE_NAME,
        token,
        httponly=True,
        samesite="strict",
        secure=os.getenv("COOKIE_SECURE") == "1",
        max_age=COOKIE_MAX_AGE,
    )


def expire_workspace_cookie(response: Response) -> None:
    """Replace any workspace cookie already set on ``response`` with an expiry."""
    prefix = f"{COOKIE_NAME}=".encode()
    # Mutate in place: Response.headers may already wrap this list.
    response.raw_headers[:] = [
        (name, value)
        for name, value in response.raw_headers
        if not (name == b"set-cookie" and value.startswith(prefix))
    ]
    response.delete_cookie(
        COOKIE_NAME,
        httponly=True,
        samesite="strict",
        secure=os.getenv("COOKIE_SECURE") == "1",
    )


def workspace(
    response: Response, dr_workspace: Annotated[str | None, Cookie()] = None
) -> str:
    """Return the browser workspace id, issuing a new cookie when absent or invalid.

    A valid cookie is re-issued on every request so its ``COOKIE_MAX_AGE``
    lifetime slides with use.

    The team app should override this dependency with its authenticated user id.
    ``agent.api:app`` does so when ``DEADLINE_IDENTITY_HEADER`` is set; this
    cookie fallback then refuses to run, so a standalone intake or scheduling
    server cannot silently ignore the sign-in requirement.
    """
    if os.getenv("DEADLINE_IDENTITY_HEADER", "").strip():
        raise LocalizedHTTPException(503, INTAKE_ERRORS, "sign_in_required")
    token = (
        dr_workspace
        if dr_workspace and TOKEN.fullmatch(dr_workspace)
        else secrets.token_urlsafe(32)
    )
    set_workspace_cookie(response, token)
    return token


Owner = Annotated[str, Depends(workspace)]


class Instructions(BaseModel):
    """Pasted assignment text.

    ``timezone`` is the workspace's IANA zone. When given, deadlines stated in
    another zone ("5 PM ET") are converted to it instead of left for review.
    """

    text: str = Field(min_length=1, max_length=80_000)
    timezone: Short | None = None


Priority = Literal["low", "normal", "high"]
# What a task is: ordinary work, or an exam or quiz whose review the planner
# spreads over several days (see scheduling.spacing).
Kind = Literal["assignment", "exam"]


def require_time(value: object) -> object:
    """Reject date-only strings, which would otherwise become midnight.

    Raises:
        ValueError: If ``value`` is a ``YYYY-MM-DD`` string with no time.
    """
    if isinstance(value, str) and DATE_ONLY.fullmatch(value):
        raise ValueError("Include a local time with the deadline.")
    return value


class StaleTask(LocalizedHTTPException):
    """409: the task was edited after the revision the caller saw.

    Callers that carry the revision they showed the student (pace apply, agent
    proposals, the task list) get this instead of overwriting the newer edit.
    The message is a catalog entry (``catalog``/``key``), so it reaches the
    student in the request's language.
    """

    def __init__(
        self, catalog: Catalog = INTAKE_ERRORS, key: str = "stale_task"
    ) -> None:
        """Answer 409 with a calm, student-facing message."""
        super().__init__(409, catalog, key)


class TaskUpdate(BaseModel):
    """A new priority, kind and/or prerequisites for one task (``PATCH /tasks/{id}``).

    ``prerequisites`` replaces the task's whole list (``[]`` clears it); each
    must be another task in this workspace, and the links must stay acyclic.
    """

    model_config = ConfigDict(extra="forbid")
    priority: Priority | None = None
    kind: Kind | None = None
    prerequisites: list[UUID] | None = Field(
        default=None, max_length=stages.MAX_PREREQUISITES
    )
    # Revision the student saw; when given, a newer edit makes this a 409.
    revision: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def require_a_change(self) -> "TaskUpdate":
        """Require at least one field to change and no repeated prerequisite.

        Raises:
            ValueError: If no field is given or an id repeats.
        """
        if self.priority is None and self.kind is None and self.prerequisites is None:
            raise ValueError("Send a priority, kind or prerequisites to change.")
        if self.prerequisites and len(set(self.prerequisites)) != len(
            self.prerequisites
        ):
            raise ValueError("List each earlier step once.")
        return self


class StageDraft(BaseModel):
    """A new stage of an assignment (``POST /tasks/{id}/stages``).

    ``due`` is a naive local time in the assignment's zone; omit it to share
    the assignment's deadline. ``revision`` is the assignment's.
    """

    model_config = ConfigDict(extra="forbid")
    title: Short
    minutes: int = Field(gt=0, le=20160)
    due: datetime | None = None
    revision: int | None = Field(default=None, ge=1)

    @field_validator("due", mode="before")
    @classmethod
    def require_time(cls, value: object) -> object:
        """Reject date-only deadlines (see :func:`require_time`)."""
        return require_time(value)


class StageOrder(BaseModel):
    """Every stage of an assignment, in its new order (``PUT .../stages``)."""

    model_config = ConfigDict(extra="forbid")
    order: list[UUID] = Field(max_length=stages.MAX_STAGES)
    revision: int | None = Field(default=None, ge=1)


class AddedStage(TypedDict):
    """Result of adding a stage.

    ``moved_minutes`` came out of the assignment's own estimate, which keeps
    at least 30 minutes (and its logged work) for its final step, so splitting
    work into stages does not double it. ``parent_minutes`` is the new estimate.
    """

    id: str
    moved_minutes: int
    parent_minutes: int


class TaskLinks(TypedDict):
    """Result of ``PATCH /tasks/{id}``."""

    priority: Priority
    kind: Kind
    prerequisites: list[str]


class Task(BaseModel):
    """A reviewed assignment. ``due`` is a naive local time in the batch zone."""

    id: UUID
    title: Short
    course: Short
    due: datetime
    minutes: int = Field(gt=0, le=20160)
    priority: Priority
    source: Short
    page: int = Field(ge=1, le=50)
    excerpt: str = Field(max_length=80_000)
    # Id of the staged document this draft was read from (see intake.library).
    document: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    # Exam or ordinary work. Omit it to keep a saved task's kind (a new task
    # is an assignment), so clients that predate it never clear an exam.
    kind: Kind | None = None
    # Revision of the saved task this edit was based on. Omit it to save a new
    # task or to deliberately replace the saved one (last write wins); when
    # given, the save is refused with 409 if the task has changed since.
    revision: int | None = Field(default=None, ge=1)

    @field_validator("due", mode="before")
    @classmethod
    def require_time(cls, value: object) -> object:
        """Reject date-only deadlines (see :func:`require_time`)."""
        return require_time(value)


class Confirmation(BaseModel):
    """A batch of reviewed tasks confirmed in one time zone."""

    tasks: list[Task] = Field(min_length=1, max_length=MAX_TASKS)
    timezone: Short


class SavedTask(TypedDict):
    """A confirmed task as stored, with ``due`` in UTC ISO 8601."""

    id: str
    title: str
    course: str
    due: str
    timezone: str
    minutes: int
    priority: Priority
    kind: Kind
    source: str
    page: int
    excerpt: str
    # Id of the saved document the task came from (None for older work); callers
    # that re-save a task must pass it back so the link survives.
    document: str | None
    completed_minutes: int
    estimated_minutes: int
    # Unique per write of the task's own fields (not logged work), and never
    # reused for the owner, even after a delete; see StaleTask.
    revision: int
    # The tasks this one comes after, the assignment it is a stage of, and its
    # 1-based place among that assignment's stages (see intake.stages).
    prerequisites: list[str]
    parent: str | None
    stage: int | None


class SavedBusy(BusyInterval):
    """A stored busy interval and the calendar file it came from."""

    source: str


class Session(BaseModel):
    """One session from the solver's independently validated output."""

    task_id: UUID
    title: Short
    start: datetime
    end: datetime


class PlanVersion(TypedDict):
    """Immutable schedule snapshot with its creation time."""

    version: int | str
    recorded: str
    sessions: list[Session]
    # Legacy intake snapshots predate the scheduling sidecar.
    shortfalls: NotRequired[list[dict[str, int | str]]]
    explanation: NotRequired[str]
    start_date: NotRequired[str]
    timezone: NotRequired[str]


class WorkEntry(BaseModel):
    """One completed work increment. Reuse entry_id when retrying."""

    entry_id: UUID
    minutes: int = Field(gt=0, le=20160)


class FinishRequest(BaseModel):
    """Mark a task done early (``POST /tasks/{id}/finish``)."""

    model_config = ConfigDict(extra="forbid")
    # Revision the student saw; when given, a newer edit makes this a 409.
    revision: int | None = Field(default=None, ge=1)


class Finished(TypedDict):
    """Result of finishing a task: its estimate now equals its logged work."""

    estimated_minutes: int
    completed_minutes: int


class CalendarWindow(TypedDict):
    """The local date and zone used when expanding an imported calendar."""

    source: str
    first_day: str
    timezone: str


class PlanningInputs(TypedDict):
    """Everything the scheduler needs for one workspace."""

    tasks: list[SavedTask]
    busy: list[SavedBusy]
    calendars: list[CalendarWindow]
    plans: list[PlanVersion]


class Confirmed(TypedDict):
    """Result of ``POST /confirm``.

    ``documents_kept`` counts documents whose full text was saved by this
    request and ``documents_skipped`` those that could not be (expired or over
    the library limits); their assignments still saved, using excerpts.
    """

    confirmed: int
    documents_kept: int
    documents_skipped: int


class Imported(TypedDict):
    """Result of ``POST /calendar``.

    ``replaced`` is true when a calendar with the same file name already
    existed in the workspace and was replaced by this import.
    """

    count: int
    source: str
    replaced: bool


def model_transport() -> httpx2.BaseTransport | None:
    """Return the HTTP transport for model calls (None: the real network).

    Tests override this dependency with a mock transport.
    """
    return None


def student_reader(
    request: Request,
    transport: Annotated[httpx2.BaseTransport | None, Depends(model_transport)],
) -> StudentReader:
    """Pick this request's reader from its bring-your-own-key headers.

    Only the student's own key is used; server environment keys never are.
    """
    return reader_for(request.headers, transport)


ChosenReader = Annotated[StudentReader, Depends(student_reader)]


class Replier:
    """Answers a parse request: the reading's headers, and drafts in its language."""

    def __init__(self, response: Response, lang: RequestLanguage) -> None:
        """Hold the response to add headers to and the language to write in."""
        self.response = response
        self.lang: Lang = lang

    def respond(self, reading: Reading) -> list[Candidate]:
        """Describe the reading in response headers and return its drafts.

        The review notes are written in English by the readers; they are put
        in the request's language here (see :mod:`intake.texts_notes`), on
        copies, so the staged drafts and the offline evaluation are unaffected.
        """
        self.response.headers.update(reading.headers())
        return [
            {**draft, "note": localize_note(draft["note"], self.lang)}
            for draft in reading.candidates
        ]


Answers = Annotated[Replier, Depends(Replier)]


def require_csrf_header(request: Request) -> None:
    """Refuse a bulk write that lacks the app's own ``X-Requested-With`` header.

    The workspace cookie is ``SameSite=Strict``; the header is a second guard
    because a cross-site form cannot set it without a CORS preflight.

    Raises:
        HTTPException: 403 when the header is missing or has another value.
    """
    if request.headers.get(CSRF_HEADER) != CSRF_VALUE:
        raise LocalizedHTTPException(
            403, INTAKE_ERRORS, "csrf_header", header=CSRF_HEADER, value=CSRF_VALUE
        )


def attach_document(
    owner: str,
    name: str,
    pages: list[str],
    candidates: list[Candidate],
    weights: Sequence[Weight] = (),
) -> None:
    """Stage the parsed text and tag each draft with the staged document's id.

    The document's grading ``weights`` are staged with it. Nothing is kept
    until the student confirms a draft from it (see :mod:`intake.library`).
    Staging is best effort: if the database cannot take it the drafts are
    returned without an id and Q&A uses excerpts. The text is never logged.
    """
    if not candidates:
        return
    try:
        with database() as db:
            document = library.stage(db, owner, name, pages, utc_now())
            if document is not None:
                library.store_weights(db, owner, document, weights)
    except sqlite3.Error as exc:
        LOG.warning("Could not stage a parsed document: %s", type(exc).__name__)
        return
    if document is not None:
        for candidate in candidates:
            candidate["document"] = document


# Parsing can spend the student's model key, so it is tied to a workspace like
# every other route: in sign-in mode a request without a valid identity is
# refused before any model call. It stages the parsed text as a pending
# document (see ``attach_document``), which can evict an older pending one, so
# it carries the same CSRF header guard as other state-changing routes.
@router.post("/parse/text", dependencies=[Depends(require_csrf_header)])
def parse_text(
    body: Instructions, chosen: ChosenReader, answers: Answers, owner: Owner
) -> list[Candidate]:
    """Extract editable candidates from pasted instructions.

    With a usable key in the BYOK headers the student's model reads the text
    (see :mod:`intake.assisted`); otherwise, or if it fails, the rules do.
    """
    try:
        reading = read_document(
            [body.text],
            "Pasted instructions",
            body.timezone,
            chosen.model,
            unusable=chosen.unusable,
        )
    except DocumentError as exc:
        raise HTTPException(422, str(exc)) from exc
    attach_document(
        owner, "Pasted instructions", [body.text], reading.candidates, reading.weights
    )
    return answers.respond(reading)


def upload_bytes(file: UploadFile, suffix: str, limit: int) -> bytes:
    """Read an upload, enforcing its extension and a byte ``limit``.

    Raises:
        HTTPException: 422 for the wrong extension, 413 when over ``limit``.
    """
    if not (file.filename or "").lower().endswith(suffix):
        raise LocalizedHTTPException(
            422, INTAKE_ERRORS, "wrong_file_type", suffix=suffix
        )
    data = file.file.read(limit + 1)
    if len(data) > limit:
        raise LocalizedHTTPException(
            413, INTAKE_ERRORS, "file_too_big", limit_kib=limit // 1024
        )
    return data


def filename(file: UploadFile) -> str:
    """Return the upload's base name, stripped of any client-side directories."""
    return (file.filename or "Upload").replace("\\", "/").split("/")[-1][:200]


@router.post("/parse/pdf", dependencies=[Depends(require_csrf_header)])
def parse_pdf(
    file: Annotated[UploadFile, File()],
    chosen: ChosenReader,
    answers: Answers,
    owner: Owner,
    tz_name: Annotated[str | None, Form(alias="timezone", max_length=100)] = None,
) -> list[Candidate]:
    """Extract candidates, with page numbers, from a selectable-text PDF.

    The optional ``timezone`` form field and the reader choice work like
    :func:`parse_text`'s.
    """
    if tz_name is not None:
        try:
            zone(tz_name)
        except CalendarError as exc:
            raise HTTPException(422, str(exc)) from exc
    data = upload_bytes(file, ".pdf", MAX_PDF_BYTES)
    try:
        pages = pdf_pages(data)
        reading = read_document(
            pages,
            filename(file),
            tz_name,
            chosen.model,
            unusable=chosen.unusable,
        )
    except DocumentError as exc:
        raise HTTPException(422, str(exc)) from exc
    attach_document(owner, filename(file), pages, reading.candidates, reading.weights)
    return answers.respond(reading)


def planning_inputs(owner: str) -> PlanningInputs:
    """Return confirmed tasks and busy intervals for a trusted ``owner`` id."""
    with database() as db:
        db.execute("BEGIN")
        return read_planning_inputs(db, owner)


def read_planning_inputs(db: sqlite3.Connection, owner: str) -> PlanningInputs:
    """Read ``owner``'s planning inputs inside the caller's open transaction.

    :func:`planning_inputs` is the usual entry point; a trial write
    (:func:`trial_inputs`) reads through its own connection to see its
    uncommitted rows.
    """
    tasks = db.execute(
        "SELECT id,title,course,due,timezone,t.minutes AS estimated_minutes,"
        " COALESCE(w.done,0) AS completed_minutes, t.revision AS revision,"
        " MAX(0,t.minutes-COALESCE(w.done,0)) AS minutes,priority,"
        " COALESCE(kind,'assignment') AS kind,source,"
        " page,excerpt,document,parent FROM intake_tasks t LEFT JOIN"
        " (SELECT task,SUM(minutes) AS done FROM intake_work WHERE owner=?"
        " GROUP BY task) w ON t.id=w.task WHERE t.owner=? ORDER BY due,title",
        (owner, owner),
    )
    # Rows mirror the SELECT column lists and the column types in MIGRATIONS.
    saved = cast("list[SavedTask]", [dict(row) for row in tasks])
    graph = stages.load_graph(db, owner)
    positions = stages.stage_positions(
        (
            stages.StageRow(t["id"], t["parent"], t["due"], t["title"])
            for t in saved
            if t["parent"] is not None
        ),
        graph,
    )
    for item in saved:
        item["prerequisites"] = sorted(graph.get(item["id"], ()))
        item["stage"] = positions.get(item["id"])
    spans = db.execute(
        "SELECT source, start, end FROM intake_busy WHERE owner=? ORDER BY start, end",
        (owner,),
    )
    busy = cast("list[SavedBusy]", [dict(row) for row in spans])
    plans = db.execute(
        "SELECT version, recorded, sessions FROM intake_plans "
        "WHERE owner=? ORDER BY version DESC",
        (owner,),
    )
    calendars = db.execute(
        "SELECT source,first_day,timezone FROM intake_calendars WHERE owner=?"
        " ORDER BY source",
        (owner,),
    )
    return {
        "calendars": cast("list[CalendarWindow]", [dict(row) for row in calendars]),
        "tasks": saved,
        "busy": busy,
        "plans": [
            PlanVersion(
                version=r["version"],
                recorded=r["recorded"],
                sessions=[Session.model_validate(v) for v in json.loads(r["sessions"])],
            )
            for r in plans
        ],
    }


def search_tasks(owner: str, query: str, course: str = "") -> list[str]:
    """Retrieve this owner's task IDs for ``query``, best match first.

    Builds a workspace-local full-text index over title, course and excerpt for
    this small academic workload and ranks with :func:`intake.lexical.ranked_rowids`
    (OR-matching with a relevance floor). The index only ever holds the
    owner's rows, and student input never reaches the FTS query language.
    """
    if not lexical.terms(query):
        return []
    with database() as db:
        db.execute(
            "CREATE VIRTUAL TABLE temp.lookup USING fts5("
            f"id UNINDEXED,title,course,excerpt,tokenize='{lexical.TOKENIZER}')"
        )
        # The course filter is applied in Python so "COMS 4995" also finds
        # "COMS W4995" (see lexical.same_course); the owner filter stays in SQL.
        rows = db.execute(
            "SELECT id,title,course,excerpt FROM intake_tasks WHERE owner=?",
            (owner,),
        )
        db.executemany(
            "INSERT INTO lookup VALUES (?,?,?,?)",
            [tuple(r) for r in rows if lexical.same_course(course, r["course"])],
        )
        rowids = lexical.ranked_rowids(db, query, TASK_WEIGHTS)
        ids = {r[0]: r[1] for r in db.execute("SELECT rowid,id FROM lookup")}
        return [ids[rowid] for rowid in rowids]


@router.get("/search")
def search_workspace(owner: Owner, q: Short, course: str = "") -> list[str]:
    """Return matching saved assignment IDs, ranked within this workspace."""
    return search_tasks(owner, q, course)


class WorkState(NamedTuple):
    """What a write transaction finds out before logging work.

    ``entry`` is the ``(task, minutes)`` already stored under the entry id, or
    ``None`` for a new entry. ``remaining`` is the minutes left on the task, or
    ``None`` when this owner has no such task.
    """

    entry: tuple[str, int] | None
    remaining: int | None


def work_state(
    db: sqlite3.Connection, owner: str, task_id: str, entry_id: str
) -> WorkState:
    """Read the idempotency and remaining-minutes facts for one work entry.

    Call it inside a ``BEGIN IMMEDIATE`` transaction and write before it ends,
    so concurrent callers see each other's entries. :func:`record_work` and
    :func:`log_work_capped` differ only in what they do with the answer.
    """
    stored = db.execute(
        "SELECT task,minutes FROM intake_work WHERE owner=? AND entry=?",
        (owner, entry_id),
    ).fetchone()
    task = db.execute(
        "SELECT minutes FROM intake_tasks WHERE owner=? AND id=?", (owner, task_id)
    ).fetchone()
    remaining = None
    if task is not None:
        done = db.execute(
            "SELECT COALESCE(SUM(minutes),0) FROM intake_work WHERE owner=? AND task=?",
            (owner, task_id),
        ).fetchone()[0]
        remaining = int(task[0]) - int(done)
    return WorkState((stored[0], int(stored[1])) if stored else None, remaining)


class WorkRow(NamedTuple):
    """One completed-work entry to store."""

    entry_id: str
    task_id: str
    minutes: int
    recorded: datetime


def append_work(db: sqlite3.Connection, owner: str, row: WorkRow) -> None:
    """Insert one completed-work entry, stamped in UTC."""
    db.execute(
        "INSERT INTO intake_work(owner,entry,task,minutes,recorded) VALUES (?,?,?,?,?)",
        (
            owner,
            row.entry_id,
            row.task_id,
            row.minutes,
            row.recorded.astimezone(UTC).isoformat(),
        ),
    )


@router.post("/tasks/{task_id}/work")
def record_work(task_id: UUID, body: WorkEntry, owner: Owner) -> dict[str, int]:
    """Log completed minutes once, within the remaining estimate."""
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        state = work_state(db, owner, str(task_id), str(body.entry_id))
        if state.entry:
            if state.entry != (str(task_id), body.minutes):
                raise LocalizedHTTPException(409, INTAKE_ERRORS, "work_entry_used")
            return {"logged_minutes": body.minutes}
        if state.remaining is None:
            raise LocalizedHTTPException(404, INTAKE_ERRORS, "task_not_found")
        if body.minutes > state.remaining:
            raise LocalizedHTTPException(409, INTAKE_ERRORS, "work_changed")
        append_work(
            db,
            owner,
            WorkRow(str(body.entry_id), str(task_id), body.minutes, utc_now()),
        )
    return {"logged_minutes": body.minutes}


def check_recorded(recorded: datetime, within: tuple[datetime, datetime]) -> None:
    """Refuse a work stamp outside the server-known ``within`` (start, end).

    Stops a derived stamp from backdating work to an arbitrary day. Raises
    ValueError when ``recorded`` is naive or outside the closed window.
    """
    if recorded.utcoffset() is None or not within[0] <= recorded <= within[1]:
        raise ValueError("recorded must be an aware instant inside the session.")


def log_work_capped(
    owner: str,
    task_id: str,
    entry_id: str,
    minutes: int,
    recorded: datetime | None = None,
) -> int:
    """Log up to ``minutes`` of work, never beyond the assignment's estimate.

    Used by session check-ins, where the student's answer must not fail just
    because the assignment has less left than the session. ``entry_id`` makes
    the call idempotent: when that entry already exists its minutes are
    returned unchanged. Returns the minutes logged, which is 0 when nothing is
    left or the assignment was deleted.

    ``recorded`` is the timezone-aware instant stamped on the entry, which
    decides the local day whose daily limit the work uses; it defaults to now.
    Callers that derive it should vet it with ``check_recorded`` first.
    Raises ValueError for a naive ``recorded``.
    """
    stamp = utc_now() if recorded is None else recorded
    if stamp.utcoffset() is None:
        raise ValueError("recorded must be timezone-aware.")
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        state = work_state(db, owner, task_id, entry_id)
        if state.entry:
            return state.entry[1]
        if state.remaining is None:
            return 0
        logged = max(0, min(minutes, state.remaining))
        if logged:
            append_work(db, owner, WorkRow(entry_id, task_id, logged, stamp))
        return logged


EMPTY_FINISH = INTAKE_ERRORS.text("en", "empty_finish")


def finish_task(owner: str, task_id: str, revision: int | None) -> Finished:
    """Mark a task done early by lowering its estimate to the work logged.

    The task then counts as finished everywhere (the plan, "Clear finished"
    and pace learning, where it is a sample that took less than its first
    estimate). A task already finished is returned unchanged, so a retry of
    a request that succeeded is not refused for its old ``revision``.

    Raises:
        HTTPException: 404 when the task is not in this workspace, 409
            (``StaleTask``) for an old ``revision``, and 422
            (:data:`EMPTY_FINISH`) when no work is logged on it yet.
    """
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT minutes,revision FROM intake_tasks WHERE owner=? AND id=?",
            (owner, task_id),
        ).fetchone()
        if row is None:
            raise LocalizedHTTPException(404, INTAKE_ERRORS, "task_not_found")
        done = int(
            db.execute(
                "SELECT COALESCE(SUM(minutes),0) FROM intake_work"
                " WHERE owner=? AND task=?",
                (owner, task_id),
            ).fetchone()[0]
        )
        if done >= row["minutes"]:
            return {"estimated_minutes": int(row["minutes"]), "completed_minutes": done}
        if revision is not None and revision != row["revision"]:
            raise StaleTask
        if done == 0:
            raise LocalizedHTTPException(422, INTAKE_ERRORS, "empty_finish")
        (fresh,) = next_revisions(db, owner, 1)
        db.execute(
            "UPDATE intake_tasks SET minutes=?,revision=? WHERE owner=? AND id=?",
            (done, fresh, owner, task_id),
        )
    return {"estimated_minutes": done, "completed_minutes": done}


@router.post("/tasks/{task_id}/finish")
def finish(task_id: UUID, body: FinishRequest, owner: Owner) -> Finished:
    """Mark a task done early (see :func:`finish_task`)."""
    return finish_task(owner, str(task_id), body.revision)


@router.get("/workspace")
def read_workspace(owner: Owner) -> PlanningInputs:
    """Return the current browser workspace's saved planning inputs."""
    return planning_inputs(owner)


@router.post("/confirm")
def confirm(body: Confirmation, owner: Owner) -> Confirmed:
    """Atomically upsert reviewed tasks, converting deadlines to UTC.

    Raises:
        HTTPException: 422 for an invalid zone, an offset-qualified,
            DST-ambiguous or out-of-range deadline, a stage due after its
            assignment (either one edited), or exceeding the workspace task
            limit; 409 (``StaleTask``) when a task carrying a ``revision``
            changed since.
    """
    return save_tasks(owner, [(task, body.timezone) for task in body.tasks])


def save_tasks(owner: str, items: Sequence[tuple[Task, str]]) -> Confirmed:
    """Upsert tasks, each in its own time zone, in one all-or-nothing transaction.

    Every task's ``revision`` (when given) is checked inside the same
    ``BEGIN IMMEDIATE`` transaction that writes the batch, so one stale or
    refused item rolls back all of them. ``confirm`` is the one-zone case;
    pace apply calls this directly because its tasks can differ in zone.

    Raises:
        HTTPException: as for :func:`confirm`.
    """
    with database() as db:
        count = write_tasks(db, owner, items)
        # Keep the text of each document a confirmed draft came from, once.
        # A document that does not fit never fails the confirmation.
        # Only a draft being confirmed (no revision) keeps text: re-saving a
        # saved task (pace apply, an agent update) must not make a pending copy
        # of its document durable.
        courses: dict[str, str] = {}
        library.purge_expired(db, utc_now())
        for task, _ in items:
            if task.document and task.revision is None:
                courses.setdefault(task.document, task.course)
        kept = sum(library.keep(db, owner, d, c, utc_now()) for d, c in courses.items())
    return {
        "confirmed": count,
        "documents_kept": kept,
        "documents_skipped": len(courses) - kept,
    }


def edited_task(
    row: SavedTask,
    *,
    minutes: int | None = None,
    due: datetime | None = None,
    timezone: str | None = None,
    revision: int | None = None,
) -> tuple[Task, str]:
    """Rebuild a saved task as a :class:`Task` with a new estimate and/or deadline.

    Returns the task and the zone its naive ``due`` is in, ready for
    :func:`save_tasks` or :func:`trial_inputs`. A new ``due`` is a naive local
    time in ``timezone``; without one the saved deadline is kept in the task's
    own zone. ``minutes`` is the whole estimate (logged work included), and
    ``revision`` is the one the student saw (see :class:`StaleTask`).
    Everything else, including the saved document link, is kept as stored.
    """
    if due is None:
        zone_name = row["timezone"]
        local = datetime.fromisoformat(row["due"]).astimezone(zone(zone_name))
        due = local.replace(tzinfo=None)
    else:
        zone_name = timezone or row["timezone"]
    task = Task.model_validate(
        {
            "id": row["id"],
            "title": row["title"],
            "course": row["course"],
            "due": due,
            "minutes": row["estimated_minutes"] if minutes is None else minutes,
            "priority": row["priority"],
            "source": row["source"],
            "page": row["page"],
            "excerpt": row["excerpt"],
            "document": row["document"],
            "revision": revision,
        }
    )
    return task, zone_name


def trial_inputs(owner: str, items: Sequence[tuple[Task, str]]) -> PlanningInputs:
    """Return the planning inputs ``owner`` would have if ``items`` were saved.

    Runs the exact write :func:`save_tasks` runs, with all its checks (stale
    revision, estimate below logged work, stage deadlines, task limits, zone
    and deadline rules), inside a transaction that is rolled back, then reads
    the inputs through that same transaction. Nothing is stored, no revision
    is used up and no document text is kept.

    Raises:
        HTTPException: as for :func:`confirm`.
    """
    with trial_database() as db:
        write_tasks(db, owner, items)
        return read_planning_inputs(db, owner)


def write_tasks(
    db: sqlite3.Connection, owner: str, items: Sequence[tuple[Task, str]]
) -> int:
    """Upsert ``items`` and check the result, inside the caller's transaction.

    Starts the transaction itself (``BEGIN IMMEDIATE``) and leaves it open for
    the caller to commit or discard. Returns how many tasks were written.

    Raises:
        HTTPException: as for :func:`confirm`; the caller's transaction must
            then be rolled back, as both callers' context managers do.
    """
    records: list[tuple[Any, ...]] = []
    for task, timezone in items:
        records.append(
            (
                owner,
                str(task.id),
                task.title,
                task.course,
                utc_due(task.due, timezone),
                timezone,
                task.minutes,
                task.priority,
                task.source,
                task.page,
                task.excerpt,
                task.document,
                task.kind,
            )
        )
    # Take the write lock before counting so concurrent batches cannot
    # jointly exceed the limit.
    db.execute("BEGIN IMMEDIATE")
    # Refuse an edit based on an older read before writing anything.
    stored_revisions = dict(
        db.execute("SELECT id,revision FROM intake_tasks WHERE owner=?", (owner,))
    )
    if any(
        t.revision is not None and stored_revisions.get(str(t.id)) != t.revision
        for t, _ in items
    ):
        raise StaleTask
    completed = dict(
        db.execute(
            "SELECT task,SUM(minutes) FROM intake_work WHERE owner=? GROUP BY task",
            (owner,),
        )
    )
    if any(r[6] < completed.get(r[1], 0) for r in records):
        raise LocalizedHTTPException(409, INTAKE_ERRORS, "estimate_below_done")
    records = [
        (*record, revision)
        for record, revision in zip(
            records, next_revisions(db, owner, len(records)), strict=True
        )
    ]
    db.executemany(
        "INSERT INTO intake_tasks(owner,id,title,course,due,"
        "timezone,minutes,priority,source,page,excerpt,document,kind,revision)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
        " ON CONFLICT(owner,id) DO UPDATE SET title=excluded.title,"
        "course=excluded.course,due=excluded.due,timezone=excluded.timezone,"
        "minutes=excluded.minutes,priority=excluded.priority,"
        "source=excluded.source,page=excluded.page,excerpt=excluded.excerpt,"
        "document=COALESCE(excluded.document,intake_tasks.document),"
        "kind=COALESCE(excluded.kind,intake_tasks.kind),"
        "revision=excluded.revision",
        records,
    )
    check_stage_deadlines(db, owner, {r[1] for r in records})
    # Count after the upsert so a re-confirmed task is not counted twice;
    # raising rolls the whole batch back.
    check_capacity(db, owner)
    return len(records)


LATE_STAGE = INTAKE_ERRORS.text("en", "late_stage")


def check_stage_deadlines(db: sqlite3.Connection, owner: str, ids: set[str]) -> None:
    """Refuse a save that leaves a stage due after its assignment.

    :func:`add_stage` never creates such a stage; this keeps later edits of
    either the assignment or the stage to the same rule. Only pairs touching
    ``ids`` (the tasks just written) are checked. Call it after the write, in
    the same transaction, so raising rolls the whole batch back.

    Raises:
        HTTPException: 422 (:data:`LATE_STAGE`).
    """
    pairs = db.execute(
        "SELECT s.id,s.due,p.id,p.due FROM intake_tasks s JOIN intake_tasks p"
        " ON p.owner=s.owner AND p.id=s.parent WHERE s.owner=?",
        (owner,),
    )
    for stage, stage_due, parent, parent_due in pairs:
        touched = stage in ids or parent in ids
        if touched and datetime.fromisoformat(stage_due) > datetime.fromisoformat(
            parent_due
        ):
            raise LocalizedHTTPException(422, INTAKE_ERRORS, "late_stage")


def utc_due(local: datetime, timezone: str) -> str:
    """Convert a naive local deadline in ``timezone`` to UTC ISO 8601.

    Raises:
        HTTPException: 422 for an invalid zone, an offset-qualified time, a
            time skipped or repeated by a DST change, or an out-of-range date.
    """
    try:
        tz = zone(timezone)
    except CalendarError as exc:
        raise HTTPException(422, str(exc)) from exc
    if local.tzinfo is not None:
        raise LocalizedHTTPException(422, INTAKE_ERRORS, "local_datetime")
    aware = local.replace(tzinfo=tz)
    # Wall-clock times that are skipped or repeated by a DST transition
    # have different offsets for fold=0 and fold=1.
    if aware.utcoffset() != aware.replace(fold=1).utcoffset():
        raise LocalizedHTTPException(422, INTAKE_ERRORS, "ambiguous_clock")
    try:
        return aware.astimezone(UTC).isoformat()
    except OverflowError as exc:
        raise LocalizedHTTPException(422, INTAKE_ERRORS, "deadline_range") from exc


def check_capacity(db: sqlite3.Connection, owner: str) -> None:
    """Refuse a write that leaves the workspace over its task limits.

    Call it after writing, inside the transaction, so raising rolls back.

    Raises:
        HTTPException: 422 over :data:`MAX_TASKS` unfinished upcoming tasks
            or :data:`MAX_STORED_TASKS` stored ones.
    """
    upcoming = db.execute(
        "SELECT COUNT(*) FROM intake_tasks t LEFT JOIN"
        " (SELECT task,SUM(minutes) AS done FROM intake_work WHERE owner=?"
        "  GROUP BY task) w ON w.task=t.id"
        " WHERE t.owner=? AND t.due>? AND t.minutes>COALESCE(w.done,0)",
        (owner, owner, utc_now().isoformat(timespec="seconds")),
    ).fetchone()[0]
    if upcoming > MAX_TASKS:
        raise LocalizedHTTPException(
            422, INTAKE_ERRORS, "too_many_tasks", limit=MAX_TASKS
        )
    stored = db.execute(
        "SELECT COUNT(*) FROM intake_tasks WHERE owner=?", (owner,)
    ).fetchone()[0]
    if stored > MAX_STORED_TASKS:
        raise LocalizedHTTPException(
            422, INTAKE_ERRORS, "too_many_stored", limit=MAX_STORED_TASKS
        )


@router.post("/calendar")
def import_calendar(
    owner: Owner,
    start: Annotated[date, Form()],
    tz_name: Annotated[str, Form(alias="timezone")],
    file: Annotated[UploadFile, File()],
) -> Imported:
    """Replace this file's busy intervals with those in the 14-day window.

    Existing intervals from the same file name are only replaced after the new
    calendar parses successfully; ``replaced`` reports whether there were any.

    Raises:
        HTTPException: 422 for an invalid calendar, zone or window, or a new
            file beyond the ``MAX_CALENDARS`` limit.
    """
    data = upload_bytes(file, ".ics", MAX_ICS_BYTES)
    try:
        spans = busy_intervals(data, start, tz_name)
    except CalendarError as exc:
        raise HTTPException(422, str(exc)) from exc
    source = filename(file)
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        sources = {
            r[0]
            for r in db.execute(
                "SELECT source FROM intake_calendars WHERE owner=?"
                " UNION SELECT source FROM intake_busy WHERE owner=?",
                (owner, owner),
            )
        }
        replaced = source in sources
        if not replaced and len(sources) >= MAX_CALENDARS:
            raise LocalizedHTTPException(
                422, INTAKE_ERRORS, "too_many_calendars", limit=MAX_CALENDARS
            )
        db.execute(
            "DELETE FROM intake_busy WHERE owner=? AND source=?", (owner, source)
        )
        db.execute(
            "INSERT OR REPLACE INTO intake_calendars(owner,source,first_day,timezone)"
            " VALUES (?,?,?,?)",
            (owner, source, start.isoformat(), tz_name),
        )
        db.executemany(
            "INSERT INTO intake_busy(owner,source,start,end) VALUES (?,?,?,?)",
            [(owner, source, s["start"], s["end"]) for s in spans],
        )
    return {"count": len(spans), "source": source, "replaced": replaced}


@router.patch("/tasks/{task_id}")
def update_task(task_id: UUID, body: TaskUpdate, owner: Owner) -> TaskLinks:
    """Change one task's priority, kind and/or the tasks it comes after.

    All are part of the planning fingerprint, so drafts made before the
    change can no longer be approved until the student replans. The task's
    revision changes once however much changed.

    Raises:
        HTTPException: 404 when the task is not in this workspace, 409
            (``StaleTask``) for an old ``revision``, and 422 when a
            prerequisite is not in this workspace or the links would loop.
    """
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        return write_task_links(db, task_id, body, owner)


def write_task_links(
    db: sqlite3.Connection, task_id: UUID, body: TaskUpdate, owner: str
) -> TaskLinks:
    """Write task details and graph links inside the caller's transaction."""
    task = str(task_id)
    row = db.execute(
        "SELECT revision,priority,COALESCE(kind,'assignment') FROM intake_tasks"
        " WHERE owner=? AND id=?",
        (owner, task),
    ).fetchone()
    if row is None:
        raise LocalizedHTTPException(404, INTAKE_ERRORS, "task_not_found")
    if body.revision is not None and body.revision != row[0]:
        raise StaleTask
    graph = stages.load_graph(db, owner)
    if body.prerequisites is not None:
        after = {k: set(v) for k, v in graph.items()}
        after[task] = {str(p) for p in body.prerequisites}
        # Only this task's links change; the write below bumps it once.
        relink(db, owner, graph, after)
        graph = after
    priority: Priority = body.priority or row[1]
    kind: Kind = body.kind or row[2]
    (revision,) = next_revisions(db, owner, 1)
    db.execute(
        "UPDATE intake_tasks SET priority=?,kind=?,revision=? WHERE owner=? AND id=?",
        (priority, kind, revision, owner, task),
    )
    return {
        "priority": priority,
        "kind": kind,
        "prerequisites": sorted(graph.get(task, ())),
    }


def relink(
    db: sqlite3.Connection,
    owner: str,
    before: stages.Graph,
    after: stages.Graph,
) -> set[str]:
    """Check and save new links; return the tasks whose prerequisites changed.

    Callers bump those tasks' revisions (see :func:`bump_revisions`).

    Raises:
        HTTPException: 422 when a link names a task outside this workspace or
            the links would loop.
    """
    known = {
        r[0] for r in db.execute("SELECT id FROM intake_tasks WHERE owner=?", (owner,))
    }
    try:
        stages.check_graph({k: v for k, v in after.items() if v}, known)
    except stages.LinkError as exc:
        raise HTTPException(422, str(exc)) from exc
    return stages.save_graph(db, owner, before, {k: v for k, v in after.items() if v})


def bump_revisions(db: sqlite3.Connection, owner: str, tasks: Iterable[str]) -> None:
    """Give each of ``tasks`` a new revision, so older reads of them get 409."""
    ordered = sorted(set(tasks))
    db.executemany(
        "UPDATE intake_tasks SET revision=? WHERE owner=? AND id=?",
        [
            (revision, owner, task)
            for task, revision in zip(
                ordered, next_revisions(db, owner, len(ordered)), strict=True
            )
        ],
    )


class StageParent(NamedTuple):
    """The assignment a stage route works on."""

    due: str
    timezone: str
    minutes: int
    revision: int
    stages: list[str]


def stage_parent(
    db: sqlite3.Connection, owner: str, parent: str, revision: int | None
) -> StageParent:
    """Load an assignment and its stages in order for a stage route.

    Raises:
        HTTPException: 404 when it is not in this workspace, 409 for an old
            ``revision``, and 422 when it is itself a stage.
    """
    row = db.execute(
        "SELECT due,timezone,minutes,revision,parent FROM intake_tasks"
        " WHERE owner=? AND id=?",
        (owner, parent),
    ).fetchone()
    if row is None:
        raise LocalizedHTTPException(404, INTAKE_ERRORS, "task_not_found")
    if revision is not None and revision != row["revision"]:
        raise StaleTask
    if row["parent"] is not None:
        raise LocalizedHTTPException(422, INTAKE_ERRORS, "stage_of_stage")
    rows = db.execute(
        "SELECT id,parent,due,title FROM intake_tasks WHERE owner=? AND parent=?",
        (owner, parent),
    )
    positions = stages.stage_positions(
        [stages.StageRow(*r) for r in rows], stages.load_graph(db, owner)
    )
    return StageParent(
        row["due"],
        row["timezone"],
        row["minutes"],
        row["revision"],
        sorted(positions, key=positions.__getitem__),
    )


@router.post("/tasks/{task_id}/stages", status_code=201)
def add_stage(task_id: UUID, body: StageDraft, owner: Owner) -> AddedStage:
    """Add a stage after an assignment's last one, before its own final step.

    The stage copies the assignment's course, priority, kind, zone and source, and
    its deadline unless ``due`` gives an earlier one. Its minutes move out of
    the assignment's estimate as far as the assignment can spare them (see
    :class:`AddedStage`).

    Raises:
        HTTPException: 404, 409 and 422 as for :func:`stage_parent`; 422 for
            more than :data:`stages.MAX_STAGES` stages, a deadline after the
            assignment's, or a full workspace.
    """
    parent = str(task_id)
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        found = stage_parent(db, owner, parent, body.revision)
        if len(found.stages) >= stages.MAX_STAGES:
            raise LocalizedHTTPException(
                422, INTAKE_ERRORS, "too_many_stages", limit=stages.MAX_STAGES
            )
        due = found.due
        if body.due is not None:
            due = utc_due(body.due, found.timezone)
            if datetime.fromisoformat(due) > datetime.fromisoformat(found.due):
                raise LocalizedHTTPException(422, INTAKE_ERRORS, "stage_after_parent")
        done = db.execute(
            "SELECT COALESCE(SUM(minutes),0) FROM intake_work WHERE owner=? AND task=?",
            (owner, parent),
        ).fetchone()[0]
        # The assignment keeps its logged work and at least one block for its
        # own final step; the rest of the stage's time comes out of it.
        spare = max(0, found.minutes - max(30, int(done)))
        moved = min(spare, body.minutes)
        stage = str(uuid4())
        (first,) = next_revisions(db, owner, 1)
        db.execute(
            "INSERT INTO intake_tasks(owner,id,title,course,due,timezone,minutes,"
            "priority,kind,source,page,excerpt,document,parent,revision)"
            " SELECT owner,?,?,course,?,timezone,?,priority,kind,source,page,"
            "excerpt,document,id,? FROM intake_tasks WHERE owner=? AND id=?",
            (stage, body.title, due, body.minutes, first, owner, parent),
        )
        db.execute(
            "UPDATE intake_tasks SET minutes=minutes-? WHERE owner=? AND id=?",
            (moved, owner, parent),
        )
        graph = stages.load_graph(db, owner)
        after = stages.chain(graph, parent, [*found.stages, stage])
        bump_revisions(db, owner, relink(db, owner, graph, after) | {parent})
        check_capacity(db, owner)
    return {
        "id": stage,
        "moved_minutes": moved,
        "parent_minutes": found.minutes - moved,
    }


@router.put("/tasks/{task_id}/stages")
def reorder_stages(
    task_id: UUID, body: StageOrder, owner: Owner
) -> dict[str, list[str]]:
    """Put an assignment's stages in a new order, all at once.

    ``order`` must list exactly the current stages. The assignment and every
    task whose links changed get a new revision.

    Raises:
        HTTPException: 404, 409 and 422 as for :func:`stage_parent`; 409 when
            ``order`` is not exactly the current stages; 422 when the new
            order would loop with other links.
    """
    parent = str(task_id)
    order = [str(stage) for stage in body.order]
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        found = stage_parent(db, owner, parent, body.revision)
        if sorted(order) != sorted(found.stages):
            raise StaleTask(key="stale_stages")
        graph = stages.load_graph(db, owner)
        after = stages.chain(graph, parent, order)
        bump_revisions(db, owner, relink(db, owner, graph, after) | {parent})
    return {"order": order}


def detach_work(db: sqlite3.Connection, owner: str, task_id: str) -> None:
    """Keep a deleted task's work entries as a tombstone, detached from any task.

    The entries keep their minutes and ``recorded`` stamp, so the work still
    counts against its day's study limit, but ``task`` is emptied (no task id is
    empty) so they never count toward any task's progress, even if a task with
    the same id is saved again. Deleting the workspace removes them for good.
    """
    db.execute(
        "UPDATE intake_work SET task='' WHERE owner=? AND task=?", (owner, task_id)
    )


@router.post("/tasks/clear-finished", dependencies=[Depends(require_csrf_header)])
def clear_finished(owner: Owner) -> dict[str, int]:
    """Delete this workspace's finished tasks, keeping their logged minutes.

    A task is finished when its logged minutes reach its estimate. Like a
    single delete, it removes the task row and detaches its ``intake_work``
    entries (see :func:`detach_work`) so the day's study limit stays spent.
    Plans and check-ins elsewhere refer to tasks by id only and simply stop
    listing a task that no longer exists. Unfinished tasks, even past due, stay,
    and so does an assignment with an unfinished stage.

    Returns:
        ``{"removed": n}``, the number of tasks deleted (0 is a success).
    """
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        ids = [
            r[0]
            for r in db.execute(
                "SELECT t.id FROM intake_tasks t LEFT JOIN"
                " (SELECT task,SUM(minutes) AS done FROM intake_work WHERE owner=?"
                "  GROUP BY task) w ON w.task=t.id"
                " WHERE t.owner=? AND t.minutes<=COALESCE(w.done,0)",
                (owner, owner),
            )
        ]
        # An assignment is not finished while any of its stages is open.
        finished = set(ids)
        waiting = {
            r[0]
            for r in db.execute(
                "SELECT parent,id FROM intake_tasks"
                " WHERE owner=? AND parent IS NOT NULL",
                (owner,),
            )
            if r[1] not in finished
        }
        ids = [i for i in ids if i not in waiting]
        remove_tasks(db, owner, ids)
    return {"removed": len(ids)}


def remove_tasks(db: sqlite3.Connection, owner: str, ids: Sequence[str]) -> None:
    """Delete tasks, detach their work and re-stitch the links around them.

    A task whose prerequisites change this way gets a new revision.
    """
    for i in ids:
        detach_work(db, owner, i)
    db.executemany(
        "DELETE FROM intake_tasks WHERE owner=? AND id=?", [(owner, i) for i in ids]
    )
    graph = stages.load_graph(db, owner)
    after = stages.without(graph, ids)
    changed = stages.save_graph(db, owner, graph, after)
    bump_revisions(db, owner, changed - set(ids))


@router.delete("/tasks/{task_id}", status_code=204)
def delete_task(task_id: UUID, owner: Owner) -> None:
    """Delete one confirmed task from this workspace, keeping its logged minutes.

    The work entries are detached, not deleted (see :func:`detach_work`).
    Deleting an assignment deletes its stages too; tasks that came after a
    deleted one now come after its own prerequisites (see
    :func:`intake.stages.without`).

    Raises:
        HTTPException: 404 when the task is not in this workspace.
    """
    task = str(task_id)
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        found = db.execute(
            "SELECT 1 FROM intake_tasks WHERE owner=? AND id=?", (owner, task)
        ).fetchone()
        if found is None:
            raise LocalizedHTTPException(404, INTAKE_ERRORS, "task_not_found")
        staged = [
            r[0]
            for r in db.execute(
                "SELECT id FROM intake_tasks WHERE owner=? AND parent=?", (owner, task)
            )
        ]
        remove_tasks(db, owner, [*staged, task])


DocumentId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


@router.get("/documents")
def list_documents(owner: Owner) -> list[library.SavedDocument]:
    """List this workspace's saved documents (names and sizes, never text)."""
    with database() as db:
        return library.listing(db, owner)


@router.delete("/documents/{document_id}", status_code=204)
def delete_document(document_id: DocumentId, owner: Owner) -> None:
    """Delete one saved document's text; assignments keep their excerpts.

    Raises:
        HTTPException: 404 when the document is not saved in this workspace.
    """
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        if not library.remove(db, owner, document_id):
            raise LocalizedHTTPException(404, INTAKE_ERRORS, "document_not_found")


def document_pieces(owner: str, course: str = "") -> list[library.Piece]:
    """Return every searchable piece of this owner's documents.

    Saved documents come first. Assignments whose document was not saved (work
    confirmed before documents were kept, or a document that did not fit) fall
    back to their source excerpts. Only ``owner``'s rows are read.
    """
    with database() as db:
        found = library.pieces(db, owner, course)
        saved = library.saved_ids(db, owner)
        rows = db.execute(
            "SELECT course,source,page,excerpt,document FROM intake_tasks"
            " WHERE owner=? ORDER BY due,title",
            (owner,),
        )
        return found + library.excerpt_pieces(map(dict, rows), course, saved)


@router.delete("/calendars/{source}", status_code=204)
def delete_calendar(
    source: Annotated[str, StringConstraints(min_length=1, max_length=200)],
    owner: Owner,
) -> None:
    """Delete one imported calendar's window and busy intervals.

    ``source`` is the stored base file name, percent-encoded in the path.

    Raises:
        HTTPException: 404 when no calendar with that name is in this workspace.
    """
    args = (owner, source)
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        deleted = sum(
            db.execute(statement, args).rowcount for statement in CALENDAR_DELETES
        )
        if not deleted:
            raise LocalizedHTTPException(404, INTAKE_ERRORS, "calendar_not_found")


def delete_owner_data(owner: str) -> None:
    """Delete every intake record for ``owner`` in one transaction.

    That is tasks, logged work, busy intervals, calendars and legacy plan
    snapshots. Scheduling and agent data live in their own stores; the apps
    that mount this one delete those first (see ``scheduling.api`` and
    ``agent.api``).
    """
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        for statement in WORKSPACE_DELETES:
            db.execute(statement, (owner,))


@router.delete("/workspace", status_code=204)
def delete_workspace(owner: Owner, response: Response) -> None:
    """Delete this workspace's intake records and expire its cookie.

    Served alone, intake holds all of the workspace's data. The scheduling and
    agent apps register their own route at this path, which also clears their
    stores before calling ``delete_owner_data``.
    """
    delete_owner_data(owner)
    expire_workspace_cookie(response)


app = FastAPI(title="Deadline Rescue · Intake")
# Catalog-backed errors answer in the language the request asked for.
install_localized_errors(app)
app.include_router(router)
dist = Path(__file__).parent.parent / "ui" / "dist"
if dist.exists():
    app.mount("/", StaticFiles(directory=dist, html=True))
