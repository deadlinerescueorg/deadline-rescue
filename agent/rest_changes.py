"""Rest-rule and exam proposals: payloads, card text and the changes they apply.

Two proposal kinds live here, kept apart from the older kinds in
:mod:`agent.proposals` so each can be read on its own:

* ``set_rest`` replaces the student's rest rules (days off, meal windows, the
  latest and earliest study time). The payload carries the *resulting* rules
  and the constraints revision the student saw, so Apply either saves exactly
  what the card described or, if the limits were saved since (another tab, the
  Settings page), is refused with :class:`StaleRestError` and the proposal retired.
  The write is ``rest_after`` inside ``PlanStore.update_constraints``, the same
  helper and transaction as ``PUT /constraints/rest``, so the same validation
  applies, including "at least one weekday stays open".
* ``set_task_kind`` marks a task as an exam or an ordinary assignment through
  the task edit route's handler, with the task's revision (``StaleTask``).
  Exam spacing then applies on the next replan like any other exam.

The card text is written by the server, in the turn's language, from the
change itself, so it states what Apply will do (the model's wording never
appears on it).
"""

from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Self
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, model_validator

from intake.api import Kind, TaskUpdate, update_task
from scheduling.api import RestRecord, rest_after
from scheduling.constraints import (
    WEEKDAYS,
    MealTime,
    RestSettings,
    WallTime,
    Weekday,
)
from scheduling.language import Lang
from scheduling.models import MAX_MEALS, Session
from scheduling.plan_store import PlanStore, StaleConstraintsError
from scheduling.wording import at_clock, clock, join_and, weekday_name

from .memory import Proposal
from .texts_rest import REST_TEXT


class StaleRestError(Exception):
    """The rest rules were saved after the student saw this proposal.

    Applying it now could undo the newer save, so the caller retires the
    proposal and the student asks again. A proposal re-applied after a crash
    that had already saved lands here too: the revision moved, and the rules
    it described are already in place.
    """


class RestEdit(BaseModel):
    """Changes to the rest rules, relative to the rules saved now.

    Nothing set means no change. Days and meals are added or removed one by
    one; a time is set or cleared. The result is checked as the Settings save
    checks it (see :meth:`after`).
    """

    model_config = ConfigDict(extra="forbid")
    add_days_off: list[Weekday] = Field(
        default_factory=list, max_length=len(WEEKDAYS), description="Days to rest."
    )
    remove_days_off: list[Weekday] = Field(
        default_factory=list,
        max_length=len(WEEKDAYS),
        description="Days that become study days again.",
    )
    add_meals: list[MealTime] = Field(
        default_factory=list,
        max_length=MAX_MEALS,
        description="Meal windows to keep free, on the hour or half hour (HH:MM).",
    )
    remove_meals: list[MealTime] = Field(
        default_factory=list,
        max_length=MAX_MEALS,
        description="Saved meal windows to stop protecting (same start and end).",
    )
    no_study_after: WallTime | None = Field(
        default=None, description="Latest a study block may end, HH:MM (24-hour)."
    )
    clear_no_study_after: bool = False
    no_study_before: WallTime | None = Field(
        default=None, description="Earliest a study block may start, HH:MM (24-hour)."
    )
    clear_no_study_before: bool = False

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        """Require some change and no instruction that contradicts another."""
        if not (
            self.add_days_off
            or self.remove_days_off
            or self.add_meals
            or self.remove_meals
            or self.no_study_after is not None
            or self.clear_no_study_after
            or self.no_study_before is not None
            or self.clear_no_study_before
        ):
            raise ValueError("Name at least one rest change.")
        if set(self.add_days_off) & set(self.remove_days_off):
            raise ValueError("A day cannot be both added and removed.")
        if any(meal in self.remove_meals for meal in self.add_meals):
            raise ValueError("A meal window cannot be both added and removed.")
        if self.no_study_after is not None and self.clear_no_study_after:
            raise ValueError("Set or clear the latest study time, not both.")
        if self.no_study_before is not None and self.clear_no_study_before:
            raise ValueError("Set or clear the earliest study time, not both.")
        return self

    def after(self, current: RestSettings) -> RestSettings:
        """Return ``current`` with this edit applied.

        Raises:
            pydantic.ValidationError: When the result breaks a rest rule (every
                weekday off, four meals, overlapping meals, an earliest time
                at or after the latest), exactly as the Settings save would.
        """
        days = (set(current.days_off) | set(self.add_days_off)) - set(
            self.remove_days_off
        )
        meals = [m for m in current.meals if m not in self.remove_meals]
        meals += [m for m in self.add_meals if m not in meals]
        after = current.no_study_after
        if self.clear_no_study_after:
            after = None
        elif self.no_study_after is not None:
            after = self.no_study_after
        before = current.no_study_before
        if self.clear_no_study_before:
            before = None
        elif self.no_study_before is not None:
            before = self.no_study_before
        return RestSettings(
            days_off=tuple(days),
            meals=tuple(meals),
            no_study_after=after,
            no_study_before=before,
        )


class RestPayload(BaseModel):
    """A proposal's stored change: the resulting rules and the revision seen."""

    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    rest: RestSettings


class KindPayload(BaseModel):
    """A proposal's stored change: a task's new kind and the revision seen."""

    model_config = ConfigDict(extra="forbid")
    task_id: UUID
    kind: Kind
    revision: int = Field(ge=1)


def apply_rest(owner: str, proposal: Proposal, plans: PlanStore) -> None:
    """Save the proposed rest rules if the limits are still at the seen revision.

    Raises:
        StaleRestError: When the limits were saved since the proposal was made.
        ValueError: When the stored rules no longer pass validation.
    """
    payload = RestPayload.model_validate(proposal.payload)
    record = RestRecord(**payload.rest.model_dump(), revision=payload.revision)
    try:
        plans.update_constraints(
            owner,
            lambda current: rest_after(record, current),
            expected_revision=payload.revision,
        )
    except StaleConstraintsError as error:
        raise StaleRestError from error


def apply_kind(owner: str, proposal: Proposal) -> None:
    """Mark the task as an exam or an assignment, refusing a stale revision.

    Raises:
        StaleTask: (an ``HTTPException``, 409) when the task changed since.
    """
    payload = KindPayload.model_validate(proposal.payload)
    update_task(
        payload.task_id,
        TaskUpdate(kind=payload.kind, revision=payload.revision),
        owner,
    )


def sessions_moved(
    old: RestSettings,
    new: RestSettings,
    sessions: Iterable[Session],
    now: datetime,
    timezone: str,
) -> int:
    """Count the planned sessions still ahead that the new rules rule out."""
    zone = ZoneInfo(timezone)
    before, after = old.rules(), new.rules()
    return sum(
        session.end > now
        and before.rule_during(session.start, session.end, zone) is None
        and after.rule_during(session.start, session.end, zone) is not None
        for session in sessions
    )


def _window(meal: MealTime, lang: Lang) -> str:
    """Name a meal window: ``12:00 PM to 1:00 PM`` / ``12:00 a 13:00``."""
    return REST_TEXT.text(
        lang, "window", start=clock(lang, meal.start), end=clock(lang, meal.end)
    )


def _days(days: Sequence[Weekday], lang: Lang) -> str:
    """List weekdays in words: ``Saturday and Sunday`` / ``el sábado y el domingo``."""
    names = [weekday_name(lang, WEEKDAYS.index(day)) for day in days]
    return join_and(lang, [f"el {n}" for n in names] if lang == "es" else names)


def rest_card(old: RestSettings, new: RestSettings, moved: int, lang: Lang) -> str:
    """Write the proposal card: each change, then what happens to the plan.

    ``moved`` is how many planned sessions the new rules rule out. When the
    only change is one new day off, the effect names that day ("Sunday's 2
    sessions"); otherwise it counts sessions.
    """

    def say(key: str, **fields: object) -> str:
        return REST_TEXT.text(lang, key, **fields)

    added: list[Weekday] = [
        d for d in WEEKDAYS if d in new.days_off and d not in old.days_off
    ]
    freed: list[Weekday] = [
        d for d in WEEKDAYS if d in old.days_off and d not in new.days_off
    ]
    sentences: list[str] = []
    if added:
        key = "day_off_one" if len(added) == 1 else "day_off_many"
        sentences.append(say(key, days=_days(added, lang)))
    if freed:
        key = "day_on_one" if len(freed) == 1 else "day_on_many"
        sentences.append(say(key, days=_days(freed, lang)))
    sentences += [
        say("meal_add", window=_window(m, lang))
        for m in new.meals
        if m not in old.meals
    ]
    sentences += [
        say("meal_remove", window=_window(m, lang))
        for m in old.meals
        if m not in new.meals
    ]
    if new.no_study_after != old.no_study_after:
        sentences.append(
            say("after_clear")
            if new.no_study_after is None
            else say("after_set", time=at_clock(lang, new.no_study_after))
        )
    if new.no_study_before != old.no_study_before:
        sentences.append(
            say("before_clear")
            if new.no_study_before is None
            else say("before_set", time=at_clock(lang, new.no_study_before))
        )
    only_one_day = len(sentences) == 1 and len(added) == 1
    if not moved:
        effect = say("effect_none")
    elif only_one_day:
        day = weekday_name(lang, WEEKDAYS.index(added[0]))
        effect = say(
            "effect_day_one" if moved == 1 else "effect_day_many", day=day, count=moved
        )
    else:
        effect = say("effect_one" if moved == 1 else "effect_many", count=moved)
    return ". ".join([*sentences, effect])


def kind_card(title: str, kind: Kind, lang: Lang) -> str:
    """Write the proposal card for marking or unmarking an exam."""
    key = "exam_mark" if kind == "exam" else "exam_unmark"
    return REST_TEXT.text(lang, key, title=title)
