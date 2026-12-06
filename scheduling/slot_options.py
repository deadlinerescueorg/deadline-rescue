"""Validated alternatives for moving one session or recovering missed work."""

from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from .checkins import session_blocks
from .models import BLOCK, ScheduleRequest, Session, normalize_future_sessions
from .validation import task_shortfalls, validate_schedule

RECOVERY_OPTIONS = 6
_MAX_RELOCATIONS = 48


@dataclass(frozen=True)
class Relocation:
    """A study block that also moves to make room for a recovery slot."""

    previous: Session
    current: Session


@dataclass(frozen=True)
class SlotOption:
    """One new time and any other study block it would move."""

    session: Session
    relocation: Relocation | None = None


def _pieces(session: Session) -> Iterator[Session]:
    at = session.start
    while at < session.end:
        yield Session(session.task_id, at, at + BLOCK)
        at += BLOCK


def _outside(candidate: Session, block: Session) -> bool:
    return block.end <= candidate.start or block.start >= candidate.end


def option_sessions(
    baseline: Sequence[Session],
    source: Session,
    option: SlotOption,
    now: datetime,
) -> tuple[Session, ...]:
    """Construct the new sorted plan from preserved and replaced half-hours."""
    removed = [source]
    added = list(_pieces(option.session))
    if option.relocation is not None:
        removed.append(option.relocation.previous)
        added.extend(_pieces(option.relocation.current))
    kept = [
        block
        for block in normalize_future_sessions(baseline, now)
        if all(block.task_id != old.task_id or _outside(block, old) for old in removed)
    ]
    return tuple(sorted((*kept, *added), key=lambda block: block.start))


def _candidate_starts(
    request: ScheduleRequest, source: Session, free: Sequence[datetime]
) -> Iterator[Session]:
    """Generate whole runs that fit the task's deadline and free half-hours."""
    task = next((task for task in request.tasks if task.id == source.task_id), None)
    if task is None:
        return
    duration = source.end - source.start
    available = set(free)
    for start in free:
        end = start + duration
        if end > task.due:
            return
        candidate = replace(source, start=start, end=end)
        if all(block.start in available for block in _pieces(candidate)):
            yield candidate


def _fits(
    request: ScheduleRequest,
    baseline: Sequence[Session],
    source: Session,
    option: SlotOption,
) -> bool:
    sessions = option_sessions(baseline, source, option, request.now)
    # A past, unlogged block can already leave a shortfall. Moving must
    # preserve all other future work and may never increase any shortfall.
    partial = bool(task_shortfalls(request, sessions))
    return not validate_schedule(request, sessions, partial=partial)


def slot_options(
    request: ScheduleRequest,
    baseline: Sequence[Session],
    source: Session,
    *,
    recover: bool = False,
) -> tuple[SlotOption, ...]:
    """List open starts, plus bounded single-block relocation options for recovery."""
    future = tuple(normalize_future_sessions(baseline, request.now))
    if recover:
        assigned = Counter(block.task_id for block in future)
        task = next((task for task in request.tasks if task.id == source.task_id), None)
        if task is None:
            return ()
        target = request.head_start_targets().get(task.id, task.required_blocks)
        needed = min(target - assigned[task.id], (source.end - source.start) // BLOCK)
        if needed <= 0:
            return ()
        source = replace(source, end=source.start + needed * BLOCK)
    kept = [
        block
        for block in future
        if block.task_id != source.task_id or _outside(block, source)
    ]
    occupied = {
        piece.start: block for block in session_blocks(kept) for piece in _pieces(block)
    }
    free = request.free_block_starts()
    open_options: list[SlotOption] = []
    overlapping: list[tuple[Session, Session]] = []
    whole = set(session_blocks(baseline)) if recover else set()
    for candidate in _candidate_starts(request, source, free):
        if not recover and candidate.start == source.start:
            continue
        conflicts = {
            occupied[piece.start]
            for piece in _pieces(candidate)
            if piece.start in occupied
        }
        if not conflicts:
            option = SlotOption(candidate)
            if _fits(request, future, source, option):
                open_options.append(option)
        elif recover and len(conflicts) == 1:
            (original,) = conflicts
            # Keep a started session intact even if some of its pieces lie ahead.
            if original in whole:
                overlapping.append((candidate, original))
    if not recover:
        return tuple(open_options)
    room = RECOVERY_OPTIONS - min(RECOVERY_OPTIONS - 2, len(open_options))
    bumped = _relocations(
        request,
        source,
        overlapping,
        room,
        search=RelocationSearch(future, occupied, free),
    )
    return (*open_options[: RECOVERY_OPTIONS - len(bumped)], *bumped)


@dataclass(frozen=True)
class RelocationSearch:
    """The future plan, its occupied runs, and the reusable pool of slots."""

    future: Sequence[Session]
    occupied: Mapping[datetime, Session]
    free: Sequence[datetime]


def _relocations(
    request: ScheduleRequest,
    source: Session,
    overlapping: Sequence[tuple[Session, Session]],
    room: int,
    *,
    search: RelocationSearch,
) -> list[SlotOption]:
    options: list[SlotOption] = []
    checked = 0
    destinations: dict[Session, tuple[Session, ...]] = {}
    for candidate, original in overlapping[:_MAX_RELOCATIONS]:
        if original not in destinations:
            destinations[original] = tuple(
                destination
                for destination in _candidate_starts(request, original, search.free)
                if all(
                    search.occupied.get(piece.start) in (None, original)
                    for piece in _pieces(destination)
                )
            )
        for destination in destinations[original]:
            if destination == original or not _outside(destination, candidate):
                continue
            option = SlotOption(candidate, Relocation(original, destination))
            checked += 1
            if _fits(request, search.future, source, option):
                options.append(option)
                break
            if checked >= _MAX_RELOCATIONS:
                return options
        if len(options) == room or checked >= _MAX_RELOCATIONS:
            break
    return options
