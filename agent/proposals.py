"""Apply agent proposals after the student explicitly selects Apply.

Proposals were validated when the agent created them, but the workspace may
have changed since. Each payload is validated again here and applied through
the same intake and scheduling handlers the UI uses, so their checks
(remaining minutes, DST-ambiguous deadlines, constraint schema) still hold.

Task edits are optimistic: the payload carries the task revision the student
saw when the proposal was made, and the write is refused (``StaleTask``, 409)
if the task has been edited since, including by another tab landing between
the read and the write. Limit changes read and write the constraint store
(``scheduling.plan_store``) in one transaction, so a concurrent save cannot be
lost.
Logging progress is not an edit of the task's fields: it is capped against the
remaining minutes inside one transaction, so it cannot overwrite anything.
"""

from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from intake.api import (
    Confirmation,
    Task,
    WorkEntry,
    confirm,
    planning_inputs,
    record_work,
)
from scheduling.constraints import BlockedTime, StudentConstraints
from scheduling.language import LocalizedHTTPException
from scheduling.plan_store import PlanStore

from .memory import Proposal
from .rest_changes import apply_kind, apply_rest
from .texts_errors import AGENT_ERRORS


class _Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProgressPayload(_Payload):
    """Minutes to log on one task."""

    task_id: UUID
    minutes: int = Field(gt=0, le=20_160)


class TaskUpdatePayload(_Payload):
    """A new total estimate and/or local deadline for one task."""

    task_id: UUID
    total_minutes: int | None = Field(default=None, gt=0, le=20_160)
    due_local: datetime | None = None
    # Revision the student saw; absent only on proposals made before revisions.
    revision: int | None = Field(default=None, ge=1)


class ConstraintPayload(_Payload):
    """Changes relative to the constraints current at apply time."""

    daily_max_minutes: int | None = None
    clear_daily_max: bool = False
    add_blocked: list[BlockedTime] = Field(default_factory=list, max_length=20)
    clear_blocked: bool = False


def _log_progress(owner: str, proposal: Proposal) -> None:
    """Record work with the proposal ID as the idempotent entry ID."""
    payload = ProgressPayload.model_validate(proposal.payload)
    record_work(
        payload.task_id,
        WorkEntry(entry_id=UUID(proposal.id), minutes=payload.minutes),
        owner,
    )


def _update_task(owner: str, proposal: Proposal) -> None:
    """Re-confirm one task with the revised fields, keeping everything else."""
    payload = TaskUpdatePayload.model_validate(proposal.payload)
    saved = next(
        (t for t in planning_inputs(owner)["tasks"] if t["id"] == str(payload.task_id)),
        None,
    )
    if saved is None:
        raise LocalizedHTTPException(404, AGENT_ERRORS, "task_not_found")
    zone = ZoneInfo(saved["timezone"])
    due = payload.due_local or datetime.fromisoformat(saved["due"]).astimezone(
        zone
    ).replace(tzinfo=None)
    task = Task.model_validate(
        {
            "id": payload.task_id,
            "title": saved["title"],
            "course": saved["course"],
            "due": due,
            "minutes": payload.total_minutes or saved["estimated_minutes"],
            "priority": saved["priority"],
            "source": saved["source"],
            "page": saved["page"],
            "excerpt": saved["excerpt"],
            "document": saved["document"],
            # Proposals made before revisions existed (a short window on
            # 2026-12-04) carry none. They are applied against the current
            # revision, so the read-write gap is closed but a change made since
            # the proposal was created is not detected. Treating "missing" as
            # stale would instead make every such pending proposal fail with a
            # 409 and no way to tell old from new, and the agent always sets a
            # revision now, so the risk is limited to those few proposals.
            "revision": payload.revision or saved["revision"],
        }
    )
    confirm(Confirmation(tasks=[task], timezone=saved["timezone"]), owner)


def _set_constraints(owner: str, proposal: Proposal, plans: PlanStore) -> None:
    """Apply limit changes on top of whatever is current now.

    Applying is idempotent: a blocked period already saved is not added again,
    so re-applying a proposal recovered after a crash (which may have saved
    already) leaves the same limits. Fields the proposal does not touch, such
    as study hours, are kept.
    """
    payload = ConstraintPayload.model_validate(proposal.payload)

    def merge(current: StudentConstraints) -> StudentConstraints:
        """Merge into the limits read inside the store's write transaction."""
        daily = current.daily_max_minutes
        if payload.clear_daily_max:
            daily = None
        elif payload.daily_max_minutes is not None:
            daily = payload.daily_max_minutes
        blocked = () if payload.clear_blocked else current.blocked
        # BlockedTime is frozen and hashable; dict keys keep the first of each.
        merged = tuple(dict.fromkeys((*blocked, *payload.add_blocked)))
        return StudentConstraints.model_validate(
            current.model_dump() | {"daily_max_minutes": daily, "blocked": merged}
        )

    plans.update_constraints(owner, merge)


def apply_proposal(owner: str, proposal: Proposal, plans: PlanStore) -> None:
    """Execute a proposal's change; raises HTTPException or ValueError on failure."""
    if proposal.kind == "log_progress":
        _log_progress(owner, proposal)
    elif proposal.kind == "update_task":
        _update_task(owner, proposal)
    elif proposal.kind == "set_constraints":
        _set_constraints(owner, proposal, plans)
    elif proposal.kind == "set_rest":
        apply_rest(owner, proposal, plans)
    elif proposal.kind == "set_task_kind":
        apply_kind(owner, proposal)
    else:
        raise LocalizedHTTPException(422, AGENT_ERRORS, "unknown_proposal")
