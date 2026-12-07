"""Persist versioned scheduling drafts and their explicit approvals.

Each approval takes the next value of a per-database approval sequence, so
"latest approved" follows the order approvals happened even when clocks
disagree, and approving an earlier still-current version again rolls back to
it. Unapproved drafts beyond the newest ``MAX_UNAPPROVED_DRAFTS`` per
workspace are pruned; approved versions are never deleted.
"""

import hmac
import logging
import sqlite3
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import cast
from uuid import uuid4

from pydantic import TypeAdapter, ValidationError

from .checkins import CheckIn, Outcome
from .constraints import StudentConstraints
from .export import StoredPlanVersion
from .language import DEFAULT, Lang
from .models import ScheduleRequest, Session, as_utc
from .pace import PaceSample, real_minutes, timed_minutes
from .reminders import DEFAULT_REMINDER_MINUTES, check_reminder_minutes
from .validation import validate_schedule

MAX_UNAPPROVED_DRAFTS = 50
# PRAGMA user_version 1 added plan_versions.approval_seq; 2 added session_checkins;
# 3 added pace_tasks; 4 added workspace_constraints.revision; 5 added
# session_checkins.actual_minutes.
_APPROVAL_SEQUENCE_VERSION = 1
_CHECKINS_VERSION = 2
_PACE_VERSION = 3
_CONSTRAINT_REVISION_VERSION = 4
_ACTUAL_MINUTES_VERSION = 5
_SCHEMA_VERSION = _ACTUAL_MINUTES_VERSION
_PACE_TABLE = (
    "CREATE TABLE IF NOT EXISTS pace_tasks ("
    " owner TEXT NOT NULL, task TEXT NOT NULL, course TEXT NOT NULL,"
    " first_minutes INTEGER NOT NULL, final_minutes INTEGER NOT NULL,"
    " logged INTEGER NOT NULL, adjusted INTEGER NOT NULL DEFAULT 0,"
    " PRIMARY KEY (owner, task))"
)
_CHECKINS_TABLE = (
    "CREATE TABLE IF NOT EXISTS session_checkins ("
    " owner TEXT NOT NULL, version_id TEXT NOT NULL, session_id TEXT NOT NULL,"
    " task_id TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL,"
    " outcome TEXT NOT NULL, logged_minutes INTEGER NOT NULL, recorded TEXT NOT NULL,"
    " PRIMARY KEY (owner, version_id, session_id))"
)
_LOG = logging.getLogger(__name__)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS plan_versions (
    owner TEXT NOT NULL,
    version_id TEXT NOT NULL,
    snapshot BLOB NOT NULL,
    approved_at TEXT,
    approval_seq INTEGER,
    PRIMARY KEY (owner, version_id)
);
CREATE TABLE IF NOT EXISTS workspace_constraints (
    owner TEXT PRIMARY KEY,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS workspace_reminders (
    owner TEXT PRIMARY KEY,
    minutes INTEGER NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS workspace_pins (
    owner TEXT NOT NULL,
    task TEXT NOT NULL,
    start TEXT NOT NULL,
    end TEXT NOT NULL,
    PRIMARY KEY (owner, task, start)
);
CREATE TABLE IF NOT EXISTS workspace_language (
    owner TEXT PRIMARY KEY,
    language TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS calendar_feeds (
    owner TEXT PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);
"""
_PLAN_TYPE: TypeAdapter[StoredPlanVersion] = TypeAdapter(StoredPlanVersion)


@dataclass(frozen=True)
class PaceTask:
    """A task's current estimate and logged minutes, as read from intake."""

    task_id: str
    course: str
    estimated: int
    logged: int


class StaleConstraintsError(Exception):
    """The limits changed after the revision the caller saw (another tab saved)."""


class StalePinsError(Exception):
    """The draft does not include the workspace's current pinned times."""


class StaleReminderError(Exception):
    """The reminder setting changed after the revision the caller saw."""


class UnreadableVersionError(ValueError):
    """A stored snapshot no longer decodes, e.g. its time zone was retired."""


class PlanStore:
    """SQLite storage for workspace-bound plan versions."""

    def __init__(self, path: Path) -> None:
        """Use the caller's scheduling database path."""
        self.path = path

    @contextmanager
    def _database(self) -> Iterator[sqlite3.Connection]:
        """Open one transaction and release the connection on exit."""
        with closing(sqlite3.connect(self.path, timeout=10)) as database:
            database.executescript(_SCHEMA)
            _migrate(database)
            with database:
                yield database

    def create_draft(
        self,
        owner: str,
        request: ScheduleRequest,
        sessions: Sequence[Session],
        *,
        titles: Mapping[str, str],
        input_revision: str | None = None,
    ) -> StoredPlanVersion:
        """Save a new independently validated complete plan for the trusted owner."""
        return self.save_draft(
            StoredPlanVersion(
                owner,
                uuid4().hex,
                request,
                tuple(sessions),
                tuple(sorted(titles.items())),
                input_revision=input_revision,
            )
        )

    def save_draft(
        self,
        plan: StoredPlanVersion,
        *,
        updated_constraints: tuple[StudentConstraints, int] | None = None,
    ) -> StoredPlanVersion:
        """Save a caller-built, unapproved version after validating it.

        Use a fresh ``version_id``. A ``triage`` version may leave work
        unplanned and is validated as a partial plan, now and whenever it is
        read back for approval or export; any other version must be complete.
        Passing new limits and their expected revision saves both in one transaction.
        """
        if not plan.owner.strip():
            raise ValueError("A workspace is required before saving a draft.")
        if plan.approved_at is not None:
            raise ValueError("A new draft cannot already be approved.")
        if validate_schedule(plan.request, plan.sessions, partial=plan.triage):
            raise ValueError("The draft failed independent validation.")
        snapshot = _PLAN_TYPE.dump_json(
            plan,
            exclude={
                "approved_at": True,
                "request": {
                    "window_start",
                    "window_end",
                    "_day_boundaries",
                    "_completed_work",
                },
            },
        )
        with self._database() as database:
            if updated_constraints is not None:
                limits, revision = updated_constraints
                _change_constraints(database, plan.owner, lambda _: limits, revision)
            database.execute(
                "INSERT INTO plan_versions (owner, version_id, snapshot)"
                " VALUES (?, ?, ?)",
                (plan.owner, plan.version_id, snapshot),
            )
            database.execute(
                "DELETE FROM plan_versions WHERE owner = ? AND approved_at IS NULL"
                " AND rowid NOT IN (SELECT rowid FROM plan_versions WHERE owner = ?"
                " AND approved_at IS NULL ORDER BY rowid DESC LIMIT ?)",
                (plan.owner, plan.owner, MAX_UNAPPROVED_DRAFTS),
            )
        return plan

    def get(self, owner: str, version_id: str) -> StoredPlanVersion | None:
        """Read the exact version scoped to the trusted owner.

        Raises ``UnreadableVersionError`` when the row exists but no longer
        decodes.
        """
        with self._database() as database:
            return _read_version(database, owner, version_id)

    def history(self, owner: str) -> list[StoredPlanVersion]:
        """Read this workspace's readable snapshots, newest first.

        Rows that no longer decode are logged and skipped.
        """
        with self._database() as database:
            rows = database.execute(
                "SELECT version_id,snapshot,approved_at FROM plan_versions "
                "WHERE owner=? ORDER BY rowid DESC",
                (owner,),
            ).fetchall()
        return [plan for row in rows if (plan := _readable(owner, *row)) is not None]

    def latest_approved(self, owner: str) -> StoredPlanVersion | None:
        """Read the owner's most recent approval in approval order.

        A row that no longer decodes is logged and the previous approval is
        used instead.
        """
        with self._database() as database:
            rows = database.execute(
                "SELECT version_id, snapshot, approved_at FROM plan_versions"
                " WHERE owner = ? AND approved_at IS NOT NULL"
                " ORDER BY approval_seq DESC, rowid DESC",
                (owner,),
            ).fetchall()
        return next(
            (plan for row in rows if (plan := _readable(owner, *row)) is not None),
            None,
        )

    def latest_approved_strict(self, owner: str) -> StoredPlanVersion | None:
        """Read the owner's most recent approval, never falling back to an older one.

        Returns None only when the owner has no approval at all. Raises
        ``UnreadableVersionError`` (or ``ValueError``) when the newest approval
        exists but no longer decodes, so a caller that must not silently serve
        something else (the calendar feed) can tell the two cases apart.
        """
        with self._database() as database:
            row = database.execute(
                "SELECT version_id, snapshot, approved_at FROM plan_versions"
                " WHERE owner = ? AND approved_at IS NOT NULL"
                " ORDER BY approval_seq DESC, rowid DESC LIMIT 1",
                (owner,),
            ).fetchone()
        return None if row is None else _restore_version(owner, *row)

    def approve(
        self, owner: str, version_id: str, approved_at: datetime
    ) -> StoredPlanVersion:
        """Record explicit approval, preserving an existing timestamp.

        Approving an earlier approved version again moves it to the end of
        the approval sequence, so it becomes the latest one (a rollback). Its
        original approval timestamp is kept. Approving the owner's latest
        approval again changes nothing.
        """
        approved_at = as_utc(approved_at)
        with self._database() as database:
            database.execute("BEGIN IMMEDIATE")
            plan = _read_version(database, owner, version_id)
            if plan is None:
                raise LookupError("The requested plan version is unavailable.")
            if validate_schedule(plan.request, plan.sessions, partial=plan.triage):
                raise ValueError("The requested plan failed independent validation.")
            required = plan.request.with_pins(_read_pins(database, owner, approved_at))
            if not set(required.pinned_sessions).issubset(plan.sessions):
                raise StalePinsError
            latest = database.execute(
                "SELECT version_id FROM plan_versions"
                " WHERE owner = ? AND approved_at IS NOT NULL"
                " ORDER BY approval_seq DESC, rowid DESC LIMIT 1",
                (owner,),
            ).fetchone()
            if plan.approved_at is not None and latest == (version_id,):
                return plan
            (sequence,) = database.execute(
                "SELECT COALESCE(MAX(approval_seq), 0) + 1 FROM plan_versions"
            ).fetchone()
            stamp = plan.approved_at or approved_at
            database.execute(
                "UPDATE plan_versions SET approved_at = ?, approval_seq = ?"
                " WHERE owner = ? AND version_id = ?",
                (stamp.isoformat(), sequence, owner, version_id),
            )
            return replace(plan, approved_at=stamp)

    def pins(self, owner: str, now: datetime) -> tuple[Session, ...]:
        """Return workspace pins with at least some time still ahead."""
        with self._database() as database:
            return _read_pins(database, owner, as_utc(now))

    @contextmanager
    def hold_planning_controls(
        self, owner: str, now: datetime
    ) -> Iterator[tuple[StudentConstraints | None, tuple[Session, ...]]]:
        """Read limits and pins while holding the plan store's write lock."""
        with self._database() as database:
            database.execute("BEGIN IMMEDIATE")
            yield (
                _read_constraints(database, owner),
                _read_pins(database, owner, as_utc(now)),
            )

    def set_pin(
        self,
        owner: str,
        pin: Session,
        now: datetime,
        *,
        enabled: bool,
        version_id: str | None = None,
    ) -> tuple[Session, ...]:
        """Set one exact pin or remove it, and return the new set atomically."""
        now = as_utc(now)
        with self._database() as database:
            database.execute("BEGIN IMMEDIATE")
            database.execute(
                "DELETE FROM workspace_pins WHERE owner = ? AND end <= ?",
                (owner, now.isoformat()),
            )
            if enabled:
                if (
                    version_id is not None
                    and database.execute(
                        "SELECT 1 FROM session_checkins WHERE owner = ?"
                        " AND version_id = ? AND task_id = ? AND start = ?",
                        (owner, version_id, pin.task_id, pin.start.isoformat()),
                    ).fetchone()
                ):
                    raise StalePinsError
                database.execute(
                    "INSERT INTO workspace_pins (owner, task, start, end)"
                    " VALUES (?, ?, ?, ?) ON CONFLICT(owner, task, start)"
                    " DO UPDATE SET end = excluded.end",
                    (owner, pin.task_id, pin.start.isoformat(), pin.end.isoformat()),
                )
            else:
                database.execute(
                    "DELETE FROM workspace_pins"
                    " WHERE owner = ? AND task = ? AND start = ?",
                    (owner, pin.task_id, pin.start.isoformat()),
                )
            return _read_pins(database, owner, as_utc(now))

    def delete_owner(self, owner: str) -> None:
        """Delete every version, approval, declared limit and feed of ``owner``."""
        with self._database() as database:
            database.execute("BEGIN IMMEDIATE")
            database.execute("DELETE FROM plan_versions WHERE owner = ?", (owner,))
            database.execute(
                "DELETE FROM workspace_constraints WHERE owner = ?", (owner,)
            )
            database.execute("DELETE FROM session_checkins WHERE owner = ?", (owner,))
            database.execute("DELETE FROM calendar_feeds WHERE owner = ?", (owner,))
            database.execute(
                "DELETE FROM workspace_reminders WHERE owner = ?", (owner,)
            )
            database.execute("DELETE FROM workspace_language WHERE owner = ?", (owner,))
            database.execute("DELETE FROM workspace_pins WHERE owner = ?", (owner,))
            database.execute("DELETE FROM pace_tasks WHERE owner = ?", (owner,))

    def sync_pace(self, owner: str, tasks: Iterable[PaceTask]) -> None:
        """Remember each task's first-seen estimate and its latest totals.

        ``first_minutes`` is written once, when the task is first seen, so it
        stays the student's original guess even after they raise the estimate;
        the other columns follow the task. Rows of tasks that are later
        deleted stay, so what was learned from finished work is not lost.
        """
        rows = [
            (owner, t.task_id, t.course, t.estimated, t.estimated, t.logged)
            for t in tasks
        ]
        with self._database() as database:
            database.execute("BEGIN IMMEDIATE")
            database.executemany(
                "INSERT INTO pace_tasks(owner, task, course, first_minutes,"
                " final_minutes, logged) VALUES (?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(owner, task) DO UPDATE SET course = excluded.course,"
                " final_minutes = excluded.final_minutes, logged = excluded.logged",
                rows,
            )

    def mark_pace_adjusted(
        self, owner: str, task_ids: Iterable[str], *, adjusted: bool = True
    ) -> None:
        """Flag (or, with ``adjusted=False``, unflag) tasks set from the pace.

        Setting the flag is idempotent. Callers flag before writing the new
        estimate and unflag only if that write fails (see
        ``pace_report.apply_suggestions``).
        """
        with self._database() as database:
            database.execute("BEGIN IMMEDIATE")
            database.executemany(
                "UPDATE pace_tasks SET adjusted = ? WHERE owner = ? AND task = ?",
                [(int(adjusted), owner, task_id) for task_id in task_ids],
            )

    def pace_adjusted(self, owner: str) -> set[str]:
        """Return the ids of tasks whose estimate was set from the pace."""
        with self._database() as database:
            rows = database.execute(
                "SELECT task FROM pace_tasks WHERE owner = ? AND adjusted = 1",
                (owner,),
            ).fetchall()
        return {row[0] for row in rows}

    def pace_samples(self, owner: str) -> list[PaceSample]:
        """Return one sample per finished, never-adjusted task.

        Finished means the logged minutes reached the estimate. The sample
        compares the first estimate with the minutes it took in the end:
        the logged minutes, except that sessions checked in from the focus
        timer count at the minutes the timer measured (``pace.real_minutes``,
        each bounded by ``pace.timed_minutes``). Those check-ins are summed
        across every version of the plan, just as the work they logged is.
        """
        with self._database() as database:
            rows = database.execute(
                "SELECT task, course, first_minutes, logged FROM pace_tasks"
                " WHERE owner = ? AND adjusted = 0 AND logged > 0"
                " AND logged >= final_minutes ORDER BY task",
                (owner,),
            ).fetchall()
            timed = database.execute(
                "SELECT task_id, start, end, logged_minutes, actual_minutes"
                " FROM session_checkins"
                " WHERE owner = ? AND actual_minutes IS NOT NULL",
                (owner,),
            ).fetchall()
        shares: dict[str, tuple[int, int]] = {}
        for task, start, end, logged, actual in timed:
            planned = datetime.fromisoformat(end) - datetime.fromisoformat(start)
            measured = timed_minutes(actual, int(planned.total_seconds() // 60))
            before = shares.get(task, (0, 0))
            shares[task] = (before[0] + logged, before[1] + measured)
        return [
            PaceSample(course, first, real_minutes(logged, *shares.get(task, (0, 0))))
            for task, course, first, logged in rows
        ]

    def set_feed(self, owner: str, token_hash: str, created_at: datetime) -> None:
        """Make ``token_hash`` the owner's one calendar-feed credential.

        Only the SHA-256 hex digest of the token is stored, never the token. A
        feed the owner already had is replaced in the same statement, which
        revokes its token.
        """
        if not owner.strip():
            raise ValueError("A workspace is required before creating a feed.")
        with self._database() as database:
            database.execute(
                "INSERT INTO calendar_feeds (owner, token_hash, created_at)"
                " VALUES (?, ?, ?) ON CONFLICT(owner) DO UPDATE SET"
                " token_hash = excluded.token_hash, created_at = excluded.created_at",
                (owner, token_hash, as_utc(created_at).isoformat()),
            )

    def clear_feed(self, owner: str) -> None:
        """Revoke the owner's calendar feed, if any."""
        with self._database() as database:
            database.execute("DELETE FROM calendar_feeds WHERE owner = ?", (owner,))

    def feed_created(self, owner: str) -> datetime | None:
        """When the owner's current feed link was made, or None without one."""
        with self._database() as database:
            row = database.execute(
                "SELECT created_at FROM calendar_feeds WHERE owner = ?", (owner,)
            ).fetchone()
        return None if row is None else datetime.fromisoformat(row[0])

    def feed_owner(self, token_hash: str) -> str | None:
        """Find the owner whose feed has this token hash, or None."""
        with self._database() as database:
            row = database.execute(
                "SELECT owner, token_hash FROM calendar_feeds WHERE token_hash = ?",
                (token_hash,),
            ).fetchone()
        # The lookup is already by hash, so timing reveals nothing about the
        # token; compare again in constant time before trusting the row.
        if row is None or not hmac.compare_digest(row[1], token_hash):
            return None
        return str(row[0])

    def checkins(self, owner: str, version_id: str) -> list[CheckIn]:
        """Read the owner's check-ins for one version, in session start order."""
        with self._database() as database:
            return _read_checkins(database, owner, version_id)

    def owner_checkins(self, owner: str) -> list[CheckIn]:
        """Read every check-in of the owner across all plan versions (read-only)."""
        with self._database() as database:
            rows = database.execute(
                "SELECT session_id, task_id, start, end, outcome, logged_minutes,"
                " actual_minutes FROM session_checkins WHERE owner = ?"
                " ORDER BY start, session_id",
                (owner,),
            ).fetchall()
        return [
            CheckIn(
                sid,
                task,
                datetime.fromisoformat(start),
                datetime.fromisoformat(end),
                cast("Outcome", outcome),
                minutes,
                actual,
            )
            for sid, task, start, end, outcome, minutes, actual in rows
        ]

    def record_checkin(
        self,
        owner: str,
        version_id: str,
        checkin: CheckIn,
        *,
        log_work: Callable[[], int],
        recorded_at: datetime,
    ) -> tuple[CheckIn, bool]:
        """Record ``checkin`` once per session and version, logging its work.

        ``log_work`` adds the work to the assignment and returns the minutes
        actually logged. It runs under this store's write lock and only when
        the session has no check-in yet, so a second tap, a retry or a
        concurrent request cannot log twice. It must itself be idempotent:
        if the process stops after logging but before the check-in is saved,
        the retry calls it again. Returns the stored check-in and whether it
        already existed (in which case ``checkin`` is ignored). Raises
        ``LookupError`` when the version no longer exists (e.g. just deleted).
        """
        with self._database() as database:
            database.execute("BEGIN IMMEDIATE")
            # The caller read the version before taking this lock; a deletion
            # may have committed in between, and a check-in for a deleted
            # workspace would never be removed.
            if (
                database.execute(
                    "SELECT 1 FROM plan_versions WHERE owner = ? AND version_id = ?",
                    (owner, version_id),
                ).fetchone()
                is None
            ):
                raise LookupError("The requested plan version is unavailable.")
            existing = _read_checkins(database, owner, version_id, checkin.session_id)
            if existing:
                return existing[0], True
            stored = replace(checkin, logged_minutes=log_work())
            database.execute(
                "INSERT INTO session_checkins (owner, version_id, session_id,"
                " task_id, start, end, outcome, logged_minutes, recorded,"
                " actual_minutes) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    owner,
                    version_id,
                    stored.session_id,
                    stored.task_id,
                    stored.start.isoformat(),
                    stored.end.isoformat(),
                    stored.outcome,
                    stored.logged_minutes,
                    as_utc(recorded_at).isoformat(),
                    stored.actual_minutes,
                ),
            )
            # A checked-in run is history even when answered before its end.
            database.execute(
                "DELETE FROM workspace_pins WHERE owner = ? AND task = ?"
                " AND start >= ? AND end <= ?",
                (
                    owner,
                    stored.task_id,
                    stored.start.isoformat(),
                    stored.end.isoformat(),
                ),
            )
            return stored, False

    def reminder_state(self, owner: str) -> tuple[int, int]:
        """Read the owner's reminder lead time and its revision.

        Minutes are 0 for Off. A workspace that never chose gets the default
        with revision 0. The feed calls this on every request, so a change
        reaches calendars on their next refresh.
        """
        with self._database() as database:
            row = database.execute(
                "SELECT minutes, revision FROM workspace_reminders WHERE owner = ?",
                (owner,),
            ).fetchone()
        if row is None:
            return DEFAULT_REMINDER_MINUTES, 0
        return int(row[0]), int(row[1])

    def language(self, owner: str) -> Lang:
        """Read the language the owner chose in the UI (English if never set).

        Calendar apps fetch the feed with no language header, so the UI
        stores its choice here (see :meth:`save_language`).
        """
        with self._database() as database:
            row = database.execute(
                "SELECT language FROM workspace_language WHERE owner = ?", (owner,)
            ).fetchone()
        return "es" if row is not None and row[0] == "es" else DEFAULT

    def save_language(self, owner: str, language: Lang) -> Lang:
        """Remember the owner's UI language for text written without a header.

        Like the reminder lead time this is a workspace preference, not a
        planning input, so it never makes an approved plan stale.

        Raises:
            ValueError: No workspace, or a language other than ``en``/``es``.
        """
        if not owner.strip():
            raise ValueError("A workspace is required before saving a language.")
        if language not in ("en", "es"):
            raise ValueError("The language must be en or es.")
        with self._database() as database:
            database.execute(
                "INSERT INTO workspace_language (owner, language) VALUES (?, ?)"
                " ON CONFLICT(owner) DO UPDATE SET language = excluded.language",
                (owner, language),
            )
        return language

    def reminder_minutes(self, owner: str) -> int:
        """Read just the owner's reminder lead time (0 is Off)."""
        return self.reminder_state(owner)[0]

    def save_reminder(
        self, owner: str, minutes: int, *, expected_revision: int | None = None
    ) -> tuple[int, int]:
        """Save the reminder lead time and return it with the new revision.

        Raises:
            ValueError: ``minutes`` is not an offered choice, or no workspace.
            StaleReminderError: ``expected_revision`` is given and the setting
                changed since the caller read it.
        """
        check_reminder_minutes(minutes)
        if not owner.strip():
            raise ValueError("A workspace is required before saving a reminder.")
        with self._database() as database:
            database.execute("BEGIN IMMEDIATE")
            row = database.execute(
                "SELECT revision FROM workspace_reminders WHERE owner = ?", (owner,)
            ).fetchone()
            revision = 0 if row is None else int(row[0])
            if expected_revision is not None and expected_revision != revision:
                raise StaleReminderError
            database.execute(
                "INSERT INTO workspace_reminders (owner, minutes) VALUES (?, ?)"
                " ON CONFLICT(owner) DO UPDATE SET minutes = excluded.minutes,"
                " revision = workspace_reminders.revision + 1",
                (owner, minutes),
            )
        return minutes, revision + 1

    def constraints(self, owner: str) -> StudentConstraints | None:
        """Read the owner's declared constraints, or None if never saved."""
        with self._database() as database:
            return _read_constraints(database, owner)

    def constraints_state(self, owner: str) -> tuple[StudentConstraints, int]:
        """Read the owner's limits (empty if none) with their revision (0 if none)."""
        with self._database() as database:
            row = database.execute(
                "SELECT data, revision FROM workspace_constraints WHERE owner = ?",
                (owner,),
            ).fetchone()
        if row is None:
            return StudentConstraints(), 0
        return StudentConstraints.model_validate_json(row[0]), int(row[1])

    def constraints_revision(self, owner: str) -> int:
        """Count the writes to the owner's limits; 0 if never saved."""
        return self.constraints_state(owner)[1]

    def update_constraints(
        self,
        owner: str,
        change: Callable[[StudentConstraints], StudentConstraints],
        *,
        expected_revision: int | None = None,
    ) -> tuple[StudentConstraints, int]:
        """Read, change and write the owner's limits in one transaction.

        ``change`` receives the saved limits (empty if none) and returns the new
        ones, so two writers can never both start from the same stale read.
        With ``expected_revision`` the write is refused (``StaleConstraintsError``)
        unless the limits are still at the revision the caller saw. Returns the
        saved limits and their new revision.
        """
        if not owner.strip():
            raise ValueError("A workspace is required before saving constraints.")
        with self._database() as database:
            return _change_constraints(database, owner, change, expected_revision)

    def save_constraints(
        self,
        owner: str,
        constraints: StudentConstraints,
        *,
        expected_revision: int | None = None,
    ) -> StudentConstraints:
        """Replace the owner's declared constraints as one unit."""
        return self.update_constraints(
            owner, lambda _: constraints, expected_revision=expected_revision
        )[0]


def _change_constraints(
    database: sqlite3.Connection,
    owner: str,
    change: Callable[[StudentConstraints], StudentConstraints],
    expected_revision: int | None,
) -> tuple[StudentConstraints, int]:
    """Lock and update limits within the caller's transaction."""
    database.execute("BEGIN IMMEDIATE")
    row = database.execute(
        "SELECT data, revision FROM workspace_constraints WHERE owner = ?",
        (owner,),
    ).fetchone()
    revision = 0 if row is None else int(row[1])
    if expected_revision is not None and expected_revision != revision:
        raise StaleConstraintsError
    current = (
        StudentConstraints()
        if row is None
        else StudentConstraints.model_validate_json(row[0])
    )
    updated = change(current)
    database.execute(
        "INSERT INTO workspace_constraints (owner, data) VALUES (?, ?)"
        " ON CONFLICT(owner) DO UPDATE SET data = excluded.data,"
        " revision = workspace_constraints.revision + 1",
        (owner, updated.model_dump_json()),
    )
    return updated, revision + 1


def _read_constraints(
    database: sqlite3.Connection, owner: str
) -> StudentConstraints | None:
    row = database.execute(
        "SELECT data FROM workspace_constraints WHERE owner = ?", (owner,)
    ).fetchone()
    return None if row is None else StudentConstraints.model_validate_json(row[0])


def _read_pins(
    database: sqlite3.Connection, owner: str, now: datetime
) -> tuple[Session, ...]:
    rows = database.execute(
        "SELECT task, start, end FROM workspace_pins"
        " WHERE owner = ? AND end > ? ORDER BY start, task",
        (owner, now.isoformat()),
    )
    return tuple(
        Session(task, datetime.fromisoformat(start), datetime.fromisoformat(end))
        for task, start, end in rows
    )


def _migrate(database: sqlite3.Connection) -> None:
    """Upgrade an older database in place, once per step, under a write lock.

    Version 1 adds ``approval_seq`` and numbers existing approvals in their
    timestamp order (draft order for ties), matching the old ordering.
    Version 2 adds the ``session_checkins`` table, 3 the ``pace_tasks`` one,
    4 ``workspace_constraints.revision`` and 5 the nullable
    ``session_checkins.actual_minutes``; ``_SCHEMA_VERSION`` is 5.
    """
    if database.execute("PRAGMA user_version").fetchone()[0] >= _SCHEMA_VERSION:
        return
    with database:
        database.execute("BEGIN IMMEDIATE")
        version = database.execute("PRAGMA user_version").fetchone()[0]
        if version >= _SCHEMA_VERSION:
            return
        if version < _APPROVAL_SEQUENCE_VERSION:
            _add_approval_sequence(database)
        if version < _CHECKINS_VERSION:
            database.execute(_CHECKINS_TABLE)
        if version < _PACE_VERSION:
            database.execute(_PACE_TABLE)
        if version < _CONSTRAINT_REVISION_VERSION:
            _add_constraint_revision(database)
        if version < _ACTUAL_MINUTES_VERSION:
            _add_actual_minutes(database)
        database.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")


def _add_actual_minutes(database: sqlite3.Connection) -> None:
    """Migration 5: keep the focus timer's real minutes beside each check-in.

    Existing check-ins were not timed, so they read as ``NULL`` (no timer).
    """
    columns = {
        row[1] for row in database.execute("PRAGMA table_info(session_checkins)")
    }
    if "actual_minutes" not in columns:
        database.execute(
            "ALTER TABLE session_checkins ADD COLUMN actual_minutes INTEGER"
        )


def _add_constraint_revision(database: sqlite3.Connection) -> None:
    """Migration 4: count writes to each workspace's limits (saved ones start at 1)."""
    columns = {
        row[1] for row in database.execute("PRAGMA table_info(workspace_constraints)")
    }
    if "revision" not in columns:
        database.execute(
            "ALTER TABLE workspace_constraints"
            " ADD COLUMN revision INTEGER NOT NULL DEFAULT 1"
        )


def _add_approval_sequence(database: sqlite3.Connection) -> None:
    """Migration 1: add ``approval_seq`` and number the existing approvals."""
    columns = {row[1] for row in database.execute("PRAGMA table_info(plan_versions)")}
    if "approval_seq" not in columns:
        database.execute("ALTER TABLE plan_versions ADD COLUMN approval_seq INTEGER")
    rows = database.execute(
        "SELECT rowid FROM plan_versions WHERE approved_at IS NOT NULL"
        " AND approval_seq IS NULL ORDER BY approved_at, rowid"
    ).fetchall()
    (last,) = database.execute(
        "SELECT COALESCE(MAX(approval_seq), 0) FROM plan_versions"
    ).fetchone()
    database.executemany(
        "UPDATE plan_versions SET approval_seq = ? WHERE rowid = ?",
        [(last + offset, rowid) for offset, (rowid,) in enumerate(rows, 1)],
    )


def _read_checkins(
    database: sqlite3.Connection,
    owner: str,
    version_id: str,
    session_id: str | None = None,
) -> list[CheckIn]:
    """Read check-ins for one version, or the one for ``session_id``."""
    rows = database.execute(
        "SELECT session_id, task_id, start, end, outcome, logged_minutes,"
        " actual_minutes FROM session_checkins WHERE owner = ? AND version_id = ?"
        " AND (? IS NULL OR session_id = ?) ORDER BY start, session_id",
        (owner, version_id, session_id, session_id),
    ).fetchall()
    return [
        CheckIn(
            sid,
            task,
            datetime.fromisoformat(start),
            datetime.fromisoformat(end),
            cast("Outcome", outcome),
            minutes,
            actual,
        )
        for sid, task, start, end, outcome, minutes, actual in rows
    ]


def _readable(
    owner: str, version_id: str, snapshot: bytes, stamp: str | None
) -> StoredPlanVersion | None:
    """Restore a snapshot for listing, or log and skip a corrupt row."""
    try:
        return _restore_version(owner, version_id, snapshot, stamp)
    except ValueError as error:
        _LOG.warning("Skipping unreadable plan version %s: %s", version_id, error)
        return None


def _read_version(
    database: sqlite3.Connection, owner: str, version_id: str
) -> StoredPlanVersion | None:
    """Restore a stored snapshot and its persisted approval."""
    row = database.execute(
        "SELECT snapshot, approved_at FROM plan_versions"
        " WHERE owner = ? AND version_id = ?",
        (owner, version_id),
    ).fetchone()
    if row is None:
        return None
    snapshot, stamp = row
    return _restore_version(owner, version_id, snapshot, stamp)


def _restore_version(
    owner: str, version_id: str, snapshot: bytes, stamp: str | None
) -> StoredPlanVersion:
    """Decode the version and verify that it belongs to the requested owner."""
    try:
        plan = _PLAN_TYPE.validate_json(snapshot)
    except ValidationError as error:
        raise UnreadableVersionError(str(error)) from error
    if (plan.owner, plan.version_id) != (owner, version_id):
        raise ValueError("The stored plan identity is inconsistent.")
    approved_at = as_utc(datetime.fromisoformat(stamp)) if stamp is not None else None
    return replace(plan, approved_at=approved_at)
