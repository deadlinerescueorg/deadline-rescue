"""Prepare, rehearse and serve the live class demo.

Run it from the repository root::

    python -m scripts.demo --serve        # fresh databases, inputs, app on :8000
    python -m scripts.demo --rehearse     # drive all three scenarios headlessly
    python -m scripts.demo --reset        # new databases and inputs, no server

Every run starts from throwaway SQLite files (``DEADLINE_DB``,
``DEADLINE_PLAN_DB`` and ``DEADLINE_AGENT_DB``) in a fresh folder and writes
demo inputs whose dates are computed from the day the demo runs, so nothing
goes stale. The inputs land in ``demo-output/`` (git-ignored):

* ``syllabus.txt`` and ``syllabus.pdf``: four assignments due 3 to 9 days out,
  with "ET" deadline times and "expect about N hours" estimates (scenarios 1
  and 2). The PDF is rendered with the evaluation's ``make_pdfs.render``.
* ``busy-calendar.ics``: classes and a part-time job for the next 14 days.
* ``ambiguous-deadline.txt``: one assignment due "next Friday" with no date,
  which intake must flag for review (scenario 3).
* ``overload.txt``: one extra assignment that cannot fit under the demo's
  4-hour daily limit but fits once the limit is raised by one click
  (scenario 3).

``--now <ISO instant with offset>`` freezes the clock for tests (the Playwright
suite uses it): inputs, seed and planner all use that instant. It is a flag of
this script only, so the app cannot be told to freeze time in production.

``--serve`` pins every browser to one pre-configured demo workspace (a 4-hour
daily limit and 9 AM to 9 PM study hours) by supplying the workspace cookie
when the browser has none. ``--preapprove`` additionally loads the syllabus,
the calendar and an approved plan through the public API, a fallback if the
live scenario 1 goes wrong. No model is ever called here.
"""

import argparse
import os
import sys
import tempfile
import uuid
from collections.abc import Callable, Iterator, Mapping, MutableMapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any, Final
from urllib.parse import parse_qs
from zoneinfo import ZoneInfo

import httpx2
import uvicorn
from fastapi.testclient import TestClient
from starlette.types import ASGIApp, Receive, Scope, Send

from agent.api import app as agent_app
from evaluation.intake.make_pdfs import render
from intake.api import COOKIE_NAME, database
from intake.calendars import TIMED_OUT
from intake.pdf import PDF_TIMED_OUT
from intake.sandbox import UNAVAILABLE
from scheduling.api import app as scheduling_app
from scheduling.api import planning_time
from scheduling.checkins import session_blocks
from scheduling.models import Session

ROOT: Final = Path(__file__).resolve().parent.parent
OUTPUT_DIR: Final = ROOT / "demo-output"
TIMEZONE: Final = "America/New_York"
COURSE: Final = "COMS W4995"
DEFAULT_PORT: Final = 8000
# The demo workspaces use public fixed cookies, so only this machine may connect.
HOST: Final = "127.0.0.1"
DAILY_LIMIT_MINUTES: Final = 240
STUDY_START: Final = "09:00"
STUDY_END: Final = "21:00"
MONTHS: Final = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
NOON: Final = 12

# (title, days from today, local due time, hours of effort) for the syllabus.
ASSIGNMENTS: Final[tuple[tuple[str, int, tuple[int, int], int], ...]] = (
    ("Problem Set 3", 3, (17, 0), 4),
    ("Reading Reflection", 4, (12, 0), 2),
    ("Project Checkpoint", 6, (23, 59), 6),
    ("Final Presentation", 9, (9, 0), 5),
)
# The overload lands 4 days out. With Problem Set 3 it needs 17 hours before
# then: more than 4 hours a day can ever hold, less than 6 hours a day can.
OVERLOAD_DAYS: Final = 4
OVERLOAD_HOURS: Final = 13
OVERLOAD_TITLE: Final = "Take-Home Exam"
# Weekday numbers (Monday is 0) of the busy calendar's two recurring events.
CLASS_DAYS: Final = frozenset({0, 2})
JOB_DAYS: Final = frozenset({1, 3})
CALENDAR_DAYS: Final = 14

API: Final = "/api/scheduling"
INTAKE: Final = "/api/intake"
# Writes carry the app's own CSRF header, as the pages do.
CSRF: Final = {"X-Requested-With": "deadline-rescue"}
# Demo workspaces, by the ``?demo=`` name that opens each one.
WORKSPACES: Final = ("fresh", "loaded", "missed")
DEFAULT_WORKSPACE: Final = "fresh"
# Minutes logged against Problem Set 3 in the "missed" workspace.
MISSED_LOGGED_MINUTES: Final = 30
TOKEN_LENGTH: Final = 43
# The status intake answers when it refuses a PDF or calendar.
UNPROCESSABLE: Final = 422
# Refusals that say the server, not the file, was the problem (see ``upload``).
BUSY_MESSAGES: Final = (UNAVAILABLE, TIMED_OUT, PDF_TIMED_OUT)


@dataclass(frozen=True)
class DemoFiles:
    """Paths of the generated demo inputs and the folder holding them."""

    folder: Path
    syllabus_txt: Path
    syllabus_pdf: Path
    calendar: Path
    ambiguous: Path
    overload: Path


def today_in(zone: str, now: datetime | None = None) -> date:
    """Return the calendar date in ``zone`` at ``now`` (the current time)."""
    return (now or datetime.now(UTC)).astimezone(ZoneInfo(zone)).date()


def long_date(day: date) -> str:
    """Format ``day`` as "November 29, 2026", the style the extractor reads."""
    return f"{MONTHS[day.month - 1]} {day.day}, {day.year}"


def clock_text(hour: int, minute: int) -> str:
    """Format a 24-hour time the way a syllabus would ("noon", "5:00 PM")."""
    if (hour, minute) == (NOON, 0):
        return "noon"
    suffix = "AM" if hour < NOON else "PM"
    return f"{hour % NOON or NOON}:{minute:02d} {suffix}"


def assignment_line(
    title: str, day: date, at: tuple[int, int], hours: int
) -> list[str]:
    """Return the syllabus lines for one assignment, deadline stated in ET."""
    return [
        f"{title} due {long_date(day)} at {clock_text(*at)} ET.",
        f"Expect about {hours} hours.",
    ]


def syllabus_text(today: date) -> str:
    """Build the syllabus: four assignments due 3 to 9 days after ``today``."""
    lines = [COURSE]
    for title, offset, at, hours in ASSIGNMENTS:
        lines += assignment_line(title, today + timedelta(days=offset), at, hours)
    return "\n".join(lines) + "\n"


def ambiguous_text() -> str:
    """Build one assignment whose deadline names no date, so it needs review."""
    return f"{COURSE}\nPeer Review due next Friday.\nExpect about 2 hours.\n"


def overload_text(today: date) -> str:
    """Build one extra assignment that overfills the days before it is due."""
    due = today + timedelta(days=OVERLOAD_DAYS)
    lines = [
        COURSE,
        *assignment_line(OVERLOAD_TITLE, due, (9, 0), OVERLOAD_HOURS),
    ]
    return "\n".join(lines) + "\n"


def calendar_text(today: date) -> str:
    """Build a busy calendar: classes Mon/Wed and a job Tue/Thu, 14 days out.

    Events are written one by one, with explicit dates, so the file imports
    the same way whichever weekday the demo runs on.
    """
    events: list[str] = []
    for offset in range(CALENDAR_DAYS):
        day = today + timedelta(days=offset)
        if day.weekday() in CLASS_DAYS:
            events.append(event("Class", day, (10, 0), (11, 15)))
        if day.weekday() in JOB_DAYS:
            events.append(event("Part-time job", day, (14, 0), (18, 0)))
    return "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "PRODID:-//Deadline Rescue//Demo calendar//EN",
            *events,
            "END:VCALENDAR",
            "",
        ]
    )


def event(name: str, day: date, start: tuple[int, int], end: tuple[int, int]) -> str:
    """Return one VEVENT block for ``name`` on ``day`` in the demo zone."""
    stamp = f"{day:%Y%m%d}"
    first = f"{stamp}T{start[0]:02d}{start[1]:02d}00"
    last = f"{stamp}T{end[0]:02d}{end[1]:02d}00"
    slug = name.lower().replace(" ", "-")
    return "\r\n".join(
        [
            "BEGIN:VEVENT",
            f"UID:demo-{slug}-{stamp}@deadline-rescue.invalid",
            f"DTSTAMP:{stamp}T000000Z",
            f"DTSTART;TZID={TIMEZONE}:{first}",
            f"DTEND;TZID={TIMEZONE}:{last}",
            f"SUMMARY:{name}",
            "END:VEVENT",
        ]
    )


def write_inputs(folder: Path, today: date) -> DemoFiles:
    """Write every demo input dated relative to ``today`` into ``folder``."""
    folder.mkdir(parents=True, exist_ok=True)
    syllabus = syllabus_text(today)
    files = DemoFiles(
        folder=folder,
        syllabus_txt=folder / "syllabus.txt",
        syllabus_pdf=folder / "syllabus.pdf",
        calendar=folder / "busy-calendar.ics",
        ambiguous=folder / "ambiguous-deadline.txt",
        overload=folder / "overload.txt",
    )
    files.syllabus_txt.write_text(syllabus, encoding="utf-8")
    files.syllabus_pdf.write_bytes(render(syllabus))
    files.calendar.write_bytes(calendar_text(today).encode("utf-8"))
    files.ambiguous.write_text(ambiguous_text(), encoding="utf-8")
    files.overload.write_text(overload_text(today), encoding="utf-8")
    return files


def fresh_databases(folder: Path) -> dict[str, str]:
    """Return the three database env settings, with every file starting empty.

    Only the three SQLite files (and their journals) are deleted, never the
    folder, so a caller-chosen ``--db-dir`` is safe to reuse.
    """
    folder.mkdir(parents=True, exist_ok=True)
    env = {
        "DEADLINE_DB": str(folder / "intake.sqlite3"),
        "DEADLINE_PLAN_DB": str(folder / "plans.sqlite3"),
        "DEADLINE_AGENT_DB": str(folder / "agent.sqlite3"),
    }
    for name in env.values():
        for suffix in ("", "-wal", "-shm", "-journal"):
            Path(name + suffix).unlink(missing_ok=True)
    return env


class DemoError(RuntimeError):
    """An API call the demo depends on failed, so the demo would not work."""


@dataclass(frozen=True)
class Prepared:
    """A prepared demo: its inputs, database settings and clock-derived dates."""

    files: DemoFiles
    env: Mapping[str, str]
    today: date


@dataclass(frozen=True)
class Check:
    """One verified expectation from a rehearsal."""

    label: str
    passed: bool
    detail: str = ""


JSON = dict[str, Any]


def workspace_token(name: str) -> str:
    """Return the fixed workspace cookie value for the demo workspace ``name``.

    The tokens are public and predictable on purpose: the demo server listens
    on the loopback interface only, and fixed values let a browser that kept a
    cookie from an earlier run land in the same, freshly reseeded workspace.
    """
    return f"demo-{name}".ljust(TOKEN_LENGTH, "x")


def reply(response: httpx2.Response) -> httpx2.Response:
    """Return ``response`` or raise :class:`DemoError` naming the failed call."""
    if response.is_error:
        request = response.request
        raise DemoError(
            f"{request.method} {request.url.path} answered "
            f"{response.status_code}: {response.text[:300]}"
        )
    return response


def client_for(name: str) -> TestClient:
    """Open an in-process client that holds the cookie of workspace ``name``."""
    client = TestClient(scheduling_app)
    client.cookies.set(COOKIE_NAME, workspace_token(name))
    return client


@contextmanager
def planning_clock(now: datetime) -> Iterator[None]:
    """Make the scheduling app plan as if it were ``now``, for seeding only."""
    scheduling_app.dependency_overrides[planning_time] = lambda: now
    try:
        yield
    finally:
        scheduling_app.dependency_overrides.pop(planning_time, None)


def set_limits(client: TestClient, daily_minutes: int = DAILY_LIMIT_MINUTES) -> None:
    """Save the demo's study limits (daily cap and study hours) for a workspace."""
    body = {
        "daily_max_minutes": daily_minutes,
        "blocked": [],
        "study_start": STUDY_START,
        "study_end": STUDY_END,
    }
    reply(client.put(f"{API}/constraints", json=body))


def parse_text(client: TestClient, text: str) -> list[JSON]:
    """Extract candidates from pasted text, as "Find assignments" does."""
    body = {"text": text, "timezone": TIMEZONE}
    candidates: list[JSON] = reply(
        client.post(f"{INTAKE}/parse/text", json=body, headers=CSRF)
    ).json()
    return candidates


def upload(send: Callable[[], httpx2.Response], what: str) -> httpx2.Response:
    """Send a parsed upload, trying once more if the server was too busy.

    PDF and calendar parsing run in a sandboxed child process. On a heavily
    loaded machine the server can answer that it is busy or that the parse
    timed out although the file is fine, so one such answer is announced and
    the upload repeated. Any other refusal, and a second busy answer, is
    reported by :func:`reply` as usual.
    """
    response = send()
    if response.status_code == UNPROCESSABLE and any(
        message in response.text for message in BUSY_MESSAGES
    ):
        print(
            f"demo: the server was busy parsing {what} ({response.text[:120]}); "
            "trying once more.",
            file=sys.stderr,
        )
        response = send()
    return reply(response)


def parse_pdf(client: TestClient, path: Path) -> list[JSON]:
    """Extract candidates from an uploaded PDF, as dropping a file does."""
    candidates: list[JSON] = upload(
        lambda: client.post(
            f"{INTAKE}/parse/pdf",
            files={"file": (path.name, path.read_bytes(), "application/pdf")},
            data={"timezone": TIMEZONE},
            headers=CSRF,
        ),
        path.name,
    ).json()
    return candidates


def confirm(client: TestClient, candidates: Sequence[JSON]) -> None:
    """Save reviewed candidates, as "Save assignments" does.

    Raises:
        DemoError: If a candidate still lacks a deadline or an estimate.
    """
    tasks = []
    for item in candidates:
        if not item["due"] or not item["minutes"]:
            raise DemoError(f"{item['title']} still needs a deadline or estimate.")
        tasks.append(
            {key: item[key] for key in ("id", "title", "course", "due", "minutes")}
            | {
                "priority": "normal",
                "source": item["source"],
                "page": item["page"],
                "excerpt": item["excerpt"],
            }
        )
    reply(client.post(f"{INTAKE}/confirm", json={"tasks": tasks, "timezone": TIMEZONE}))


def import_calendar(client: TestClient, path: Path, first_day: date) -> int:
    """Import a busy calendar for the 14 days from ``first_day``; return events."""
    response = upload(
        lambda: client.post(
            f"{INTAKE}/calendar",
            data={"start": first_day.isoformat(), "timezone": TIMEZONE},
            files={"file": (path.name, path.read_bytes(), "text/calendar")},
        ),
        path.name,
    )
    return int(response.json()["count"])


def window(first_day: date) -> JSON:
    """Return the planning window the UI sends with every plan request."""
    return {"start_date": first_day.isoformat(), "timezone": TIMEZONE}


def make_plan(client: TestClient, first_day: date) -> JSON:
    """Ask for a first draft; the answer is a solver outcome, even if infeasible."""
    plan: JSON = reply(client.post(f"{API}/preview", json=window(first_day))).json()
    return plan


def approve(client: TestClient, version_id: str) -> None:
    """Approve one draft, as "Approve this plan" does."""
    reply(client.post(f"{API}/versions/{version_id}/approve"))


def log_work(client: TestClient, title: str, minutes: int, now: datetime) -> None:
    """Log ``minutes`` of completed work on the assignment called ``title``.

    Intake stamps an entry with the host clock, but logged work counts against
    the daily limit of the local day it was logged on. So the entry is
    re-stamped to the frozen ``now`` straight after, in this script only.
    """
    tasks: list[JSON] = reply(client.get(f"{INTAKE}/workspace")).json()["tasks"]
    task = next(item for item in tasks if item["title"] == title)
    entry = str(uuid.uuid4())
    body = {"entry_id": entry, "minutes": minutes}
    reply(client.post(f"{INTAKE}/tasks/{task['id']}/work", json=body))
    with database() as db:
        db.execute(
            "UPDATE intake_work SET recorded=? WHERE entry=?",
            (now.astimezone(UTC).isoformat(), entry),
        )


def load_syllabus(client: TestClient, files: DemoFiles, first_day: date) -> None:
    """Save the syllabus assignments and the busy calendar in a workspace."""
    confirm(client, parse_text(client, files.syllabus_txt.read_text("utf-8")))
    import_calendar(client, files.calendar, first_day)


def finished_sessions(blocks: Sequence[JSON], now: datetime) -> list[Session]:
    """Return the whole sessions (merged blocks) that ended at or before ``now``.

    Blocks are merged first, as the check-in endpoint does, so a session that
    straddles ``now`` is not counted as finished.
    """
    whole = session_blocks(
        Session(
            b["task_id"],
            datetime.fromisoformat(b["start"]),
            datetime.fromisoformat(b["end"]),
        )
        for b in blocks
    )
    return [session for session in whole if session.end <= now]


def seed_workspaces(prepared: Prepared, now: datetime) -> None:
    """Fill the three demo workspaces through the public API.

    * ``fresh``: only the study limits, so scenario 1 starts from nothing.
    * ``loaded``: limits, syllabus and calendar saved, with no plan yet, the
      starting point of scenario 3.
    * ``missed``: the same inputs and a plan approved 24 hours ago, with only
      30 minutes of Problem Set 3 logged. The plan's earlier sessions have
      ended with no check-in, so "How did it go?" is waiting. This is the
      starting point of scenario 2.
    """
    first_day = today_in(TIMEZONE, now)
    set_limits(client_for("fresh"))
    loaded = client_for("loaded")
    set_limits(loaded)
    load_syllabus(loaded, prepared.files, first_day)
    missed = client_for("missed")
    earlier = now - timedelta(days=1)
    start = today_in(TIMEZONE, earlier)
    with planning_clock(earlier):
        set_limits(missed)
        load_syllabus(missed, prepared.files, start)
        version = make_plan(missed, start)["version_id"]
        if not isinstance(version, str):
            raise DemoError("The seeded plan for the missed-session demo is empty.")
        approve(missed, version)
    log_work(missed, "Problem Set 3", MISSED_LOGGED_MINUTES, now)
    # Scenario 2 starts at the "How did it go?" prompt, so a session must have ended.
    seeded = reply(missed.get(f"{API}/versions/latest-approved")).json()["plan"]
    if not finished_sessions(seeded["sessions"], now):
        raise DemoError("No seeded session has ended, so nothing waits for a check-in.")


def prepare(
    output: Path = OUTPUT_DIR, db_dir: Path | None = None, now: datetime | None = None
) -> Prepared:
    """Write the demo inputs, reset the databases and point the env at them.

    The ``DEADLINE_*`` variables are set in this process, so everything that
    runs afterwards (seeding, rehearsal, the server) uses the throwaway files.
    """
    moment = now or datetime.now(UTC)
    folder = db_dir or Path(tempfile.mkdtemp(prefix="deadline-demo-"))
    env = fresh_databases(folder)
    os.environ.update(env)
    today = today_in(TIMEZONE, moment)
    return Prepared(write_inputs(output, today), env, today)


def scenario_plan(prepared: Prepared, now: datetime) -> list[Check]:
    """Scenario 1: paste or upload, check, plan, approve and download the .ics."""
    client = client_for("fresh")
    files = prepared.files
    from_pdf = parse_pdf(client, files.syllabus_pdf)
    from_text = parse_text(client, files.syllabus_txt.read_text("utf-8"))
    complete = all(c["due"] and c["minutes"] for c in from_pdf)
    checks = [
        Check(
            "PDF and pasted text give the same four ready assignments",
            len(from_pdf) == len(from_text) == len(ASSIGNMENTS) and complete,
            f"pdf={len(from_pdf)} text={len(from_text)} complete={complete}",
        )
    ]
    confirm(client, from_pdf)
    events = import_calendar(client, files.calendar, prepared.today)
    with planning_clock(now):
        plan = make_plan(client, prepared.today)
        status = plan["result"]["status"]
        sessions = plan["result"]["sessions"]
        needed = sum(hours for *_, hours in ASSIGNMENTS) * 60
        planned = sum(30 for _ in sessions)
        checks.append(
            Check(
                "A feasible draft covers all the estimated work",
                status in ("feasible", "optimal") and planned == needed,
                f"status={status} planned={planned} needed={needed} busy={events}",
            )
        )
        version = plan["version_id"]
        approve(client, version)
        ics = reply(client.get(f"{API}/versions/{version}/calendar.ics"))
        events_in_ics = ics.text.count("BEGIN:VEVENT")
        merged = len(
            session_blocks(
                Session(
                    s["task_id"],
                    datetime.fromisoformat(s["start"]),
                    datetime.fromisoformat(s["end"]),
                )
                for s in sessions
            )
        )
    checks.append(
        Check(
            "Approving allows an .ics download with one event per session",
            events_in_ics == merged,
            f"events={events_in_ics} sessions={merged} blocks={len(sessions)}",
        )
    )
    return checks


def scenario_missed(now: datetime) -> list[Check]:
    """Scenario 2: replan after a missed session, keeping what still works."""
    client = client_for("missed")
    approved = reply(client.get(f"{API}/versions/latest-approved")).json()["plan"]
    previous = approved["sessions"]
    upcoming = [s for s in previous if datetime.fromisoformat(s["start"]) >= now]
    waiting = finished_sessions(previous, now)
    if not waiting:
        raise DemoError("No session of the seeded plan has ended.")
    checkin = {
        "task_id": waiting[0].task_id,
        "start": waiting[0].start.isoformat(),
        "outcome": "missed",
    }
    check_in_url = f"{API}/versions/{approved['version_id']}/checkins"
    with planning_clock(now):
        first = reply(client.post(check_in_url, json=checkin)).json()
        again = reply(client.post(check_in_url, json=checkin)).json()
        plan = reply(
            client.post(
                f"{API}/versions/{approved['version_id']}/replan",
                json=window(date.fromisoformat(approved["start_date"])),
            )
        ).json()
    changes = plan["changes"] or {"moved": [], "added": [], "removed": []}
    moved, added, removed = (len(changes[k]) for k in ("moved", "added", "removed"))
    kept = len(upcoming) - moved - removed
    explanation = plan["explanation"] or ""
    return [
        Check(
            "A finished session waits for a check-in; Missed is recorded once",
            bool(waiting)
            and first["outcome"] == "missed"
            and not first["already_recorded"]
            and again["already_recorded"],
            f"waiting={len(waiting)}",
        ),
        Check(
            "The replan is feasible and keeps most upcoming sessions",
            plan["result"]["status"] in ("feasible", "optimal") and kept > 0,
            f"kept={kept} of {len(upcoming)} upcoming",
        ),
        Check(
            "Missed work is moved or added back and each change is explained",
            moved + added > 0
            # Lines describe whole sessions, so there are at most one per block.
            and 0 < len(explanation.splitlines()) <= moved + added + removed,
            f"moved={moved} added={added} removed={removed}",
        ),
        Check(
            "The new version is a draft awaiting approval",
            isinstance(plan["version_id"], str)
            and plan["version_id"] != approved["version_id"],
            f"version={plan['version_id']}",
        ),
    ]


def scenario_clarify(prepared: Prepared, now: datetime) -> list[Check]:
    """Scenario 3: an ambiguous deadline and a workload that cannot fit."""
    client = client_for("loaded")
    files = prepared.files
    vague = parse_text(client, files.ambiguous.read_text("utf-8"))
    flagged = len(vague) == 1 and vague[0]["needs_date_review"] and not vague[0]["due"]
    checks = [
        Check(
            "The ambiguous deadline is flagged for review with no guessed date",
            flagged,
            f"candidates={[(c['title'], c['due']) for c in vague]}",
        )
    ]
    confirm(client, parse_text(client, files.overload.read_text("utf-8")))
    with planning_clock(now):
        plan = make_plan(client, prepared.today)
        explanation = plan["explanation"] or ""
        checks.append(
            Check(
                "The overload is infeasible with an explanation and no draft",
                plan["result"]["status"] == "infeasible"
                and plan["version_id"] is None
                and bool(explanation),
                f"status={plan['result']['status']} explanation={explanation[:80]!r}",
            )
        )
        titles = {
            task["id"]: task["title"]
            for task in reply(client.get(f"{INTAKE}/workspace")).json()["tasks"]
        }
        asked = [titles.get(task_id, task_id) for task_id in plan["at_risk"]]
        checks.append(
            Check(
                "The email picker starts on the Take-Home Exam",
                asked[:1] == [OVERLOAD_TITLE],
                f"at_risk={asked}",
            )
        )
        raised = DAILY_LIMIT_MINUTES + 120
        set_limits(client, raised)
        fixed = make_plan(client, prepared.today)
    checks.append(
        Check(
            f"Raising the daily limit to {raised // 60} hours makes it fit",
            fixed["result"]["status"] in ("feasible", "optimal")
            and isinstance(fixed["version_id"], str),
            f"status={fixed['result']['status']}",
        )
    )
    return checks


def rehearse(prepared: Prepared, now: datetime) -> list[Check]:
    """Seed the workspaces at ``now`` and verify all three scenarios headlessly."""
    seed_workspaces(prepared, now)
    return [
        *scenario_plan(prepared, now),
        *scenario_missed(now),
        *scenario_clarify(prepared, now),
    ]


def pinned_cookie(headers: Sequence[tuple[bytes, bytes]], query: bytes) -> bytes:
    """Choose the ``Cookie`` header value that puts a browser in a demo workspace.

    ``?demo=<name>`` selects that workspace. Otherwise a browser already in a
    demo workspace stays there, and any other cookie (or none) is replaced by
    the default one, so a stale cookie from other work can never hide the demo.
    """
    asked = parse_qs(query.decode("latin-1")).get("demo", [""])[0]
    if asked in WORKSPACES:
        return f"{COOKIE_NAME}={workspace_token(asked)}".encode()
    jar: SimpleCookie = SimpleCookie()
    for name, value in headers:
        if name == b"cookie":
            jar.load(value.decode("latin-1"))
    held = jar[COOKIE_NAME].value if COOKIE_NAME in jar else ""
    tokens = {workspace_token(name) for name in WORKSPACES}
    chosen = held if held in tokens else workspace_token(DEFAULT_WORKSPACE)
    return f"{COOKIE_NAME}={chosen}".encode()


class DemoWorkspaces:
    """ASGI wrapper that pins each request to one of the seeded workspaces.

    The built UI's static page never sets the workspace cookie itself, so when
    ``?demo=<name>`` selects a workspace the wrapper also sets that cookie on
    the response. The page's later API calls then stay in the same workspace.
    """

    def __init__(self, app: ASGIApp) -> None:
        """Wrap ``app``, the combined Deadline Rescue application."""
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Rewrite the request's ``Cookie`` header, then call the app."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = list(scope["headers"])
        query = scope.get("query_string", b"")
        cookie = pinned_cookie(headers, query)
        scope = {
            **scope,
            "headers": [(k, v) for k, v in headers if k != b"cookie"]
            + [(b"cookie", cookie)],
        }
        own = COOKIE_NAME.encode() + b"="
        if parse_qs(query.decode("latin-1")).get("demo", [""])[0] not in WORKSPACES:

            async def unpinned(message: MutableMapping[str, Any]) -> None:
                """Drop the app's own re-issue of the workspace cookie.

                The app refreshes the cookie on every answer. A request the
                previous page sent before the presenter opened another scenario
                can answer after the new page's Set-Cookie and would put the
                browser back in the old workspace, so only ``?demo=`` pages
                ever set it.
                """
                if message["type"] == "http.response.start":
                    message["headers"] = [
                        (key, value)
                        for key, value in message["headers"]
                        if not (key.lower() == b"set-cookie" and value.startswith(own))
                    ]
                await send(message)

            await self.app(scope, receive, unpinned)
            return
        set_cookie = cookie + b"; Path=/; HttpOnly; SameSite=Strict"

        async def pin(message: MutableMapping[str, Any]) -> None:
            """Add the workspace cookie to the response head.

            The reply must never be cached: the browser would answer a second
            visit to the same ``?demo=`` URL from its cache, skipping this
            Set-Cookie, and keep showing the workspace it was last in.
            """
            if message["type"] == "http.response.start":
                others = [
                    (key, value)
                    for key, value in message["headers"]
                    if key.lower() != b"cache-control"
                    and not (key.lower() == b"set-cookie" and value.startswith(own))
                ]
                message["headers"] = [
                    *others,
                    (b"set-cookie", set_cookie),
                    (b"cache-control", b"no-store"),
                ]
            await send(message)

        await self.app(scope, receive, pin)


# Chat runs on the presenter's own key, pasted in the browser; the server
# holds none, so there is no server-side assistant status to report.
ASSISTANT_NOTE = (
    "Assistant: optional. Before the chat step, paste your own Gemini or "
    "OpenRouter key in Settings → Assistant (everything else needs no key)."
)


def describe(prepared: Prepared, host: str, port: int) -> str:
    """Return the text shown before the demo: URLs, files and the chat note."""
    base = f"http://{host}:{port}"
    files = prepared.files
    return "\n".join(
        [
            f"Demo ready. Dates are relative to {prepared.today.isoformat()} (ET).",
            "",
            f"  Scenario 1, a successful plan:  {base}/?demo=fresh",
            f"  Scenario 2, a missed session:   {base}/?demo=missed",
            f"  Scenario 3, clarify or no fit:  {base}/?demo=loaded",
            "",
            "Files to drag in (scenario 1 uses the PDF and the calendar):",
            f"  syllabus PDF     {files.syllabus_pdf}",
            f"  syllabus text    {files.syllabus_txt}",
            f"  busy calendar    {files.calendar}",
            f"  ambiguous text   {files.ambiguous}",
            f"  overload text    {files.overload}",
            "",
            ASSISTANT_NOTE,
            "The workspace is a browser cookie, so open one scenario URL at a time:",
            "opening another URL switches every tab of that browser to it.",
            "Stop the server with Ctrl+C. Rerun this command to reset everything.",
        ]
    )


def serve(
    prepared: Prepared, host: str, port: int, frozen: datetime | None = None
) -> None:
    """Seed the workspaces and run the combined app until interrupted.

    ``frozen`` (the ``--now`` flag, for tests) seeds at that instant and also
    pins the planner's clock to it for the life of the server. Without it the
    seed and the planner use the real clock. Nothing but this function's
    argument can turn the freeze on, so the app itself never reads it.

    Raises:
        DemoError: If the React UI has not been built, so the page would 404.
    """
    if not (ROOT / "ui" / "dist" / "index.html").exists():
        raise DemoError("Build the UI first: cd ui && npm ci && npm run build")
    seed_workspaces(prepared, frozen or datetime.now(UTC))
    if frozen is not None:
        scheduling_app.dependency_overrides[planning_time] = lambda: frozen
    print(describe(prepared, host, port), flush=True)
    uvicorn.run(DemoWorkspaces(agent_app), host=host, port=port, log_level="warning")


def aware_instant(text: str) -> datetime:
    """Parse an ISO 8601 instant that carries a UTC offset (for ``--now``)."""
    try:
        moment = datetime.fromisoformat(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"not an ISO 8601 instant: {text}") from error
    if moment.tzinfo is None:
        raise argparse.ArgumentTypeError(f"needs a UTC offset, e.g. -05:00: {text}")
    return moment


def parser() -> argparse.ArgumentParser:
    """Build the command-line parser."""
    cli = argparse.ArgumentParser(prog="python -m scripts.demo", description=__doc__)
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--serve", action="store_true", help="start the app")
    mode.add_argument(
        "--rehearse", action="store_true", help="verify all scenarios, no server"
    )
    cli.add_argument("--port", type=int, default=DEFAULT_PORT)
    cli.add_argument("--db-dir", type=Path, help="folder for the three databases")
    cli.add_argument("--output", type=Path, default=OUTPUT_DIR, help="inputs folder")
    cli.add_argument(
        "--now",
        type=aware_instant,
        help="TEST ONLY: freeze the clock at this instant, e.g. "
        "2026-12-07T10:00:00-05:00 (default: the real clock)",
    )
    return cli


def main(argv: Sequence[str] | None = None) -> int:
    """Prepare the demo, then serve it, rehearse it or just print the inputs."""
    args = parser().parse_args(argv)
    moment: datetime = args.now or datetime.now(UTC)
    prepared = prepare(args.output, args.db_dir, moment)
    try:
        if args.serve:
            serve(prepared, HOST, args.port, args.now)
        elif args.rehearse:
            checks = rehearse(prepared, moment)
            for check in checks:
                print(f"{'PASS' if check.passed else 'FAIL'}  {check.label}")
                print(f"      {check.detail}")
            return 0 if all(check.passed for check in checks) else 1
        else:
            print(describe(prepared, HOST, args.port))
    except DemoError as error:
        print(f"demo: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
