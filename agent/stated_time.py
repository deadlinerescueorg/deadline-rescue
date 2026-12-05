"""Clock times a student stated, read from the stored chat and never from the model.

``propose_task_update`` must not guess a deadline's time of day. This module
lets it reuse a time the student already gave in an earlier message, but only
when the student's own words make clear which task the time belongs to. The
model's claim that the student said something is never evidence: only stored
``user`` messages are read, and the rules below are deliberately conservative
because a wrong deadline that looks plausible is worse than one more question.

A time is remembered for a task when, scanning the recent student messages
oldest to newest:

* a message that names the task (by title or id) and no other task, and holds
  clock times that all agree and are unambiguous, sets the time;
* a message that names only other tasks is about something else and is ignored;
* a message with a clock time that names no task, or names this task together
  with another, or holds two different or unreadable times, clears it, because
  it may revise this task's time and nothing says how.

A later clear statement therefore replaces an earlier one, and anything murky
leaves the app asking.
"""

import re
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, time, timedelta
from typing import Final

from .memory import ChatMessage

__all__ = [
    "CLOCK_TIME",
    "LOOSE_TIME",
    "RECENT_MESSAGES",
    "clock_values",
    "remembered_time",
    "stated_time",
]

# How many of the latest stored messages are read: the same window the model
# is shown as chat history (``loop.HISTORY_MESSAGES``).
RECENT_MESSAGES: Final = 10
# A time stated longer ago than this belongs to a different sitting.
MAX_AGE: Final = timedelta(hours=24)

_ENGLISH_HOURS: Final = (
    *("one", "two", "three", "four", "five", "six"),
    *("seven", "eight", "nine", "ten", "eleven", "twelve"),
)
_SPANISH_HOURS: Final = (
    *("una", "dos", "tres", "cuatro", "cinco", "seis"),
    *("siete", "ocho", "nueve", "diez", "once", "doce"),
)
_HOUR_WORDS: Final = {
    word: hour
    for words in (_ENGLISH_HOURS, _SPANISH_HOURS)
    for hour, word in enumerate(words, 1)
}
_ENGLISH: Final = "|".join(_ENGLISH_HOURS)
_SPANISH_WORDS: Final = "|".join(_SPANISH_HOURS)

# A clock time as a student writes it: "5 pm", "5:30pm", "17:00", "noon", or
# the Spanish "las 5", "17 h", "mediodía" / "medianoche". It detects that a
# time was stated; :func:`clock_values` reads what time it was.
CLOCK_TIME: Final = re.compile(
    r"\d{1,2}:\d{2}|\b\d{1,2}\s*(?:[ap]\.?\s?m\b|h\b|hrs?\b)|\b(?:noon|midnight)\b"
    r"|\b(?:las?|a\s+la)\s+(?:\d{1,2}|una|dos|tres|cuatro|cinco|seis|siete|ocho"
    r"|nueve|diez|once|doce)\b|\bmedio\s?d[ií]a\b|\bmedianoche\b"
    r"|\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
    r"\s*(?:[ap]\.?\s?m\b|o'?clock)",
    re.IGNORECASE,
)

# How each kind of mention is read, matched at the mention's first character.
_SPANISH: Final = re.compile(
    rf"(?P<a>a\s+)?las?\s+(?P<h>\d{{1,2}}|{_SPANISH_WORDS})\b(?::(?P<m>\d{{2}}))?"
    r"(?:\s*(?P<ap>[ap])\.?\s?m\b)?(?:\s*h(?:rs?)?\b)?"
    r"(?:\s+de\s+la\s+(?P<part>ma[ñn]ana|tarde|noche|madrugada))?",
    re.IGNORECASE,
)
_NOON_MIDNIGHT: Final = re.compile(
    r"(?:(?P<noon>noon|medio\s?d[ií]a)|(?P<midnight>midnight|medianoche))\b",
    re.IGNORECASE,
)
_ENGLISH_WORD: Final = re.compile(
    rf"(?P<w>{_ENGLISH})\s*(?:(?P<ap>[ap])\.?\s?m\b|o'?clock)", re.IGNORECASE
)
_DIGITS: Final = re.compile(
    r"(?P<h>\d{1,2}):(?P<m>\d{2})\s*(?:(?P<ap>[ap])\.?\s?m\b|h(?:rs?)?\b)?"
    r"|(?P<h2>\d{1,2})\s*(?:(?P<ap2>[ap])\.?\s?m\b|h(?:rs?)?\b)",
    re.IGNORECASE,
)

# Time-like wording that :data:`CLOCK_TIME` does not detect ("at 5", "17.00",
# "1700", "5 o'clock", "5 in the evening"). It is never read as a value, but a
# message with it states a time of some kind: this turn's message must not fall
# back to an earlier time, and a later one revises the earlier time.
LOOSE_TIME: Final = re.compile(
    r"\bat\s+(?:\d|" + _ENGLISH + r")\b|\b(?:[01]?\d|2[0-3])[.:][0-5]\d\b"
    r"|\b(?!(?:19|20)\d\d\b)(?:[01]\d|2[0-3])[0-5]\d\b|o'?clock"
    r"|\bde\s+la\s+(?:ma[ñn]ana|tarde|noche)\b"
    r"|\bin\s+the\s+(?:morning|afternoon|evening)\b",
    re.IGNORECASE,
)

# Wording that makes a stated time unsafe to reuse as the task's local time:
# alternatives or ranges that share one "pm" ("5 or 6 pm"), negation and doubt
# ("not due at 5", "maybe", a question), and another time zone ("17:00 UTC").
_CLOUDED: Final = re.compile(
    r"\b\d{1,2}(?::\d{2})?\s*(?:or|and|to|o|y|a|-|–|/)\s*\d{1,2}(?::\d{2})?"
    r"\s*(?:[ap]\.?\s?m\b|h\b)"
    r"|\b(?:not|never|no|maybe|perhaps|might|probably|nunca|quiz[aá]s?|tal\s+vez"
    r"|was|were|used\s+to|antes|era|fue"
    r"|utc|gmt|[ecmp][sd]t|[ecmp]t|bst|cest?|ist|jst)\b|n't\b|\?"
    r"|\b(?:utc|gmt)\s*[+-]|[+-]\d{2}:?\d{2}\b",
    re.IGNORECASE,
)

_HOURS_12: Final = range(1, 13)
_MINUTES: Final = range(60)
# From 13:00 on, an hour cannot be a 12-hour time, so "17:00" is plain.
_FIRST_24_HOUR_ONLY: Final = 13
# For each part of the day in "las cinco de la tarde", the 12-hour numbers
# people say with it and the 24-hour hour each one means. "9 de la tarde" and
# "12 de la mañana" are left out: nobody says them, so they are unreadable.
_PART_HOURS: Final[dict[str, dict[int, int]]] = {
    "mañana": {hour: hour for hour in range(1, 12)},
    "tarde": {12: 12, **{hour: hour + 12 for hour in range(1, 9)}},
    "noche": {12: 0, **{hour: hour + 12 for hour in range(6, 12)}},
    "madrugada": {12: 0, **{hour: hour for hour in range(1, 7)}},
}


def _twelve_hour(hour: int, minute: int, *, pm: bool) -> time | None:
    """Read ``hour`` of a 12-hour clock; None outside 1-12 or a bad minute."""
    if hour not in _HOURS_12 or minute not in _MINUTES:
        return None
    return time(hour % 12 + (12 if pm else 0), minute)


def _twenty_four_hour(digits: str, minute: int) -> time | None:
    """Read a 24-hour time, which has no other reading only when it is plain.

    "17", "0:30" and "07:15" cannot be a 12-hour time; "5" and "12" could be.
    """
    hour = int(digits)
    plain = hour >= _FIRST_24_HOUR_ONLY or digits.startswith("0")
    if not plain or hour not in range(24) or minute not in _MINUTES:
        return None
    return time(hour, minute)


def _part_of_day(hour: int, minute: int, part: str) -> time | None:
    """Read "las cinco de la tarde"-style times; None when the hour is odd."""
    key = part.lower().replace("manana", "mañana")
    hour24 = _PART_HOURS[key].get(hour)
    if hour24 is None or minute not in _MINUTES:
        return None
    return time(hour24, minute)


def _read_spanish(m: re.Match[str]) -> time | None:
    """Read "a las 17:00", "las 5 de la tarde" or "a la una de la noche"."""
    word = m["h"].lower()
    hour = _HOUR_WORDS.get(word, 0) or int(word)
    minute = int(m["m"] or 0)
    if m["ap"]:
        return _twelve_hour(hour, minute, pm=m["ap"].lower() == "p")
    if m["part"]:
        return _part_of_day(hour, minute, m["part"])
    # Without a part of day only "a las 17" or "las 17:00" is a time: "las 20
    # páginas" is a count.
    # CLOCK_TIME starts its match at "las", so look back for the "a".
    after_a = re.search(r"\ba\s+$", m.string[: m.start()], re.IGNORECASE)
    plain = word.isdigit() and (after_a or m["m"] or m["a"])
    return _twenty_four_hour(word, minute) if plain else None


def _read_noon_midnight(m: re.Match[str]) -> time | None:
    """Read "noon", "midnight", "mediodía" and "medianoche"."""
    return time(12) if m["noon"] else time(0)


def _read_english_word(m: re.Match[str]) -> time | None:
    """Read "five p.m."; "five o'clock" could be morning or evening."""
    if m["ap"] is None:
        return None
    return _twelve_hour(_HOUR_WORDS[m["w"].lower()], 0, pm=m["ap"].lower() == "p")


def _read_digits(m: re.Match[str]) -> time | None:
    """Read "5 pm", "5:30pm", "17:00" and "17 h"."""
    digits = m["h"] or m["h2"]
    minute = int(m["m"] or 0)
    meridiem = m["ap"] or m["ap2"]
    if meridiem:
        return _twelve_hour(int(digits), minute, pm=meridiem.lower() == "p")
    # "15 h" or "20 hrs" is a duration; only "17:00" is a plain 24-hour time.
    return _twenty_four_hour(digits, minute) if m["m"] else None


_Reader = Callable[[re.Match[str]], time | None]
_READERS: Final[tuple[tuple[re.Pattern[str], _Reader], ...]] = (
    (_SPANISH, _read_spanish),
    (_NOON_MIDNIGHT, _read_noon_midnight),
    (_ENGLISH_WORD, _read_english_word),
    (_DIGITS, _read_digits),
)


def _read(text: str, start: int) -> tuple[time | None, int]:
    """Read the clock time at ``start``: its value (None if it could be two) and end.

    Midnight is unreadable too: "due at midnight" usually means the end of the
    day, which a bare 00:00 on the same date would put a day early.
    """
    for pattern, reader in _READERS:
        if match := pattern.match(text, start):
            value = reader(match)
            return (None if value == time(0) else value), match.end()
    return None, start


def clock_values(text: str) -> list[time | None]:
    """Return one entry per clock time in ``text``: its value, or None if unclear.

    The mentions are the ones :data:`CLOCK_TIME` finds, so this agrees with the
    backstop on what counts as a stated time. "5 pm" and "17:00" have a value;
    "5:00", "las 5" and "five o'clock" are detected but could be morning or
    evening, so they are None.
    """
    values: list[time | None] = []
    read_until = 0
    for mention in CLOCK_TIME.finditer(text):
        # The detector can split one time in two ("las 5" then ":30 p. m."); a
        # mention inside a time that was already read is not another time.
        if mention.start() >= read_until:
            value, read_until = _read(text, mention.start())
            values.append(value)
    return values


def _named_tasks(content: str, titles: Mapping[str, str]) -> set[str]:
    """Return the ids of the tasks a message names by title or by id.

    A title is matched case-insensitively as whole words. When one title sits
    inside a longer matched title ("Lab" in "Lab report") the shorter match is
    dropped, so the longer task alone is named.
    """
    lowered = content.lower()
    named = {task_id for task_id in titles if task_id.lower() in lowered}
    spans: list[tuple[int, int, str]] = []
    for task_id, title in titles.items():
        words = title.split()
        if not words:
            continue
        pattern = r"(?<!\w)" + r"\s+".join(re.escape(w) for w in words) + r"(?!\w)"
        spans += [
            (m.start(), m.end(), task_id)
            for m in re.finditer(pattern, content, re.IGNORECASE)
        ]
    for start, end, task_id in spans:
        inside_longer = any(
            o_start <= start and end <= o_end and o_end - o_start > end - start
            for o_start, o_end, other in spans
            if other != task_id
        )
        if not inside_longer:
            named.add(task_id)
    return named


def remembered_time(
    history: Sequence[ChatMessage],
    task_id: str,
    titles: Mapping[str, str],
    now: datetime,
) -> time | None:
    """Return the deadline time the student stated earlier for ``task_id``.

    ``history`` is the stored chat, oldest first, without the current turn.
    ``titles`` maps every task id in the workspace to its title; it is how a
    message is tied to a task. Returns None unless the student's latest
    statement about this task's time is clear (see the module docstring).
    """
    return stated_time(history, task_id, titles, now)[0]


def stated_time(
    history: Sequence[ChatMessage],
    task_id: str,
    titles: Mapping[str, str],
    now: datetime,
) -> tuple[time | None, bool]:
    """Return the remembered time and whether the history left it unclear.

    "Unclear" means the latest recent statement that could be about this task's
    time was ambiguous: a model-supplied time cannot be checked against it.
    """
    remembered: time | None = None
    unclear = False
    for message in history[-RECENT_MESSAGES:]:
        # A multi-line message is usually pasted document text (see
        # ``loop._pasted_note``), not the student's own words.
        if (
            message.role != "user"
            or "\n" in message.content
            or now - message.created > MAX_AGE
        ):
            continue
        values = clock_values(message.content)
        if not values and LOOSE_TIME.search(message.content):
            values = [None]  # a time was stated, in a form that has no value
        if not values:
            continue
        if _CLOUDED.search(message.content):
            values.append(None)  # the time is hedged, negated or in another zone
        named = _named_tasks(message.content, titles)
        if named == {task_id}:
            distinct = set(values)
            clear = len(distinct) == 1 and None not in distinct
            remembered = values[0] if clear else None
            unclear = not clear
        elif task_id in named or not named:
            remembered = None
            unclear = True
    return remembered, unclear
