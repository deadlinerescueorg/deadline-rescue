"""Tests for the live-demo seed, rehearsal and workspace-pinning server.

The rehearsal tests run every scenario through the real combined API at
several clock times (early morning, midday, evening, late night, weekdays and
a weekend), because the demo must hold up whenever it is run, not only at a
convenient hour. No model is ever called.
"""

import asyncio
import io
import os
import tempfile
import unittest
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import cast
from unittest.mock import patch
from zoneinfo import ZoneInfo

import httpx2
import uvicorn
from fastapi.testclient import TestClient
from starlette.types import Message, Receive, Scope, Send

from agent.api import app as agent_app
from intake import calendars, pdf, sandbox
from intake.api import COOKIE_NAME, TOKEN, database
from intake.documents import extract, pdf_pages
from scheduling.api import app as scheduling_app
from scheduling.api import planning_time
from scripts import demo

TODAY = date(2026, 12, 2)
ET = ZoneInfo(demo.TIMEZONE)
CLOCKS = (
    datetime(2026, 12, 2, 3, 0, tzinfo=ET),
    datetime(2026, 12, 4, 12, 30, tzinfo=ET),
    datetime(2026, 12, 5, 20, 30, tzinfo=ET),
    datetime(2026, 12, 6, 23, 45, tzinfo=ET),
)


def frozen_at(moment: datetime) -> Callable[[], datetime]:
    """Return a planning-clock override that always answers ``moment``."""
    return lambda: moment


class Folder(unittest.TestCase):
    """Give each test a scratch folder and restore the environment after it."""

    def setUp(self) -> None:
        """Create the folder and isolate the process environment."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name)
        patcher = patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)


class Scripted:
    """A client that answers each upload with the next scripted response."""

    def __init__(self, *answers: tuple[int, object]) -> None:
        """Queue ``(status, json)`` answers, oldest first."""
        self.answers = list(answers)
        self.calls = 0

    def post(self, url: str, **_kwargs: object) -> httpx2.Response:
        """Answer one upload."""
        self.calls += 1
        status, body = self.answers.pop(0)
        return httpx2.Response(
            status, json=body, request=httpx2.Request("POST", f"http://demo{url}")
        )


class UploadRetryTests(Folder):
    """The seed retries one busy or timed-out upload and says so."""

    BUSY = (422, {"detail": sandbox.UNAVAILABLE})
    SLOW = (422, {"detail": calendars.TIMED_OUT})
    DONE = (200, {"count": 4})

    def seed(self, *answers: tuple[int, object]) -> tuple[Scripted, int, str]:
        """Import a calendar through a scripted client; return calls, count, stderr."""
        path = self.folder / "busy.ics"
        path.write_bytes(b"BEGIN:VCALENDAR\nEND:VCALENDAR\n")
        client = Scripted(*answers)
        err = io.StringIO()
        with redirect_stderr(err):
            count = demo.import_calendar(cast(TestClient, client), path, TODAY)
        return client, count, err.getvalue()

    def test_a_busy_server_is_retried_once_with_a_clear_message(self) -> None:
        """The first refusal is announced and the second try succeeds."""
        client, count, message = self.seed(self.BUSY, self.DONE)
        self.assertEqual((client.calls, count), (2, 4))
        self.assertIn("busy", message)
        self.assertIn("trying once more", message.lower())

    def test_a_timed_out_import_is_retried_once(self) -> None:
        """A parse that timed out under load gets a second chance."""
        client, count, _ = self.seed(self.SLOW, self.DONE)
        self.assertEqual((client.calls, count), (2, 4))

    def test_the_retry_happens_only_once(self) -> None:
        """A second refusal fails the seed and names the route."""
        client = Scripted(self.BUSY, self.BUSY, self.DONE)
        path = self.folder / "busy.ics"
        path.write_bytes(b"BEGIN:VCALENDAR\nEND:VCALENDAR\n")
        with (
            redirect_stderr(io.StringIO()),
            self.assertRaisesRegex(demo.DemoError, "calendar answered 422"),
        ):
            demo.import_calendar(cast(TestClient, client), path, TODAY)
        self.assertEqual(client.calls, 2)

    def test_a_real_rejection_is_not_retried(self) -> None:
        """An invalid calendar fails at once: retrying cannot help."""
        client = Scripted((422, {"detail": calendars.INVALID}), self.DONE)
        path = self.folder / "busy.ics"
        path.write_bytes(b"not a calendar")
        with self.assertRaisesRegex(demo.DemoError, "422"):
            demo.import_calendar(cast(TestClient, client), path, TODAY)
        self.assertEqual(client.calls, 1)

    def test_a_pdf_upload_is_retried_the_same_way(self) -> None:
        """The syllabus PDF gets the same single retry."""
        path = self.folder / "syllabus.pdf"
        path.write_bytes(b"%PDF-1.4\n")
        client = Scripted((422, {"detail": pdf.PDF_TIMED_OUT}), (200, []))
        with redirect_stderr(io.StringIO()):
            found = demo.parse_pdf(cast(TestClient, client), path)
        self.assertEqual((client.calls, found), (2, []))


class InputTests(Folder):
    """The generated inputs are dated relative to the day of the demo."""

    def test_syllabus_deadlines_fall_three_to_nine_days_out(self) -> None:
        """Each deadline is stated in ET with an effort estimate."""
        text = demo.syllabus_text(TODAY)
        found = extract([text], "syllabus", demo.TIMEZONE)
        self.assertEqual(len(found), len(demo.ASSIGNMENTS))
        for item in found:
            self.assertTrue(item["due"], item["title"])
            self.assertIn("Converted from ET", item["note"])
            self.assertIsNotNone(item["minutes"])
            offset = (date.fromisoformat(item["due"][:10]) - TODAY).days
            self.assertTrue(3 <= offset <= 10, offset)
        self.assertEqual(text.count(" ET."), len(demo.ASSIGNMENTS))
        self.assertEqual(text.count("Expect about"), len(demo.ASSIGNMENTS))

    def test_dates_follow_the_day_the_demo_runs(self) -> None:
        """Running on another day moves every date with it."""
        later = demo.syllabus_text(TODAY + timedelta(days=30))
        self.assertIn("January 4, 2027", later)
        self.assertNotIn("December 5, 2026", later)

    def test_clock_text_reads_like_a_syllabus(self) -> None:
        """Noon, morning and evening times format the way intake reads them."""
        self.assertEqual(demo.clock_text(12, 0), "noon")
        self.assertEqual(demo.clock_text(9, 0), "9:00 AM")
        self.assertEqual(demo.clock_text(23, 59), "11:59 PM")
        self.assertEqual(demo.clock_text(0, 30), "12:30 AM")

    def test_ambiguous_deadline_has_no_date(self) -> None:
        """A deadline of "next Friday" must stay blank and flagged, never guessed."""
        (found,) = extract([demo.ambiguous_text()], "ambiguous", demo.TIMEZONE)
        self.assertEqual(found["due"], "")
        self.assertTrue(found["needs_date_review"])
        self.assertEqual(found["minutes"], 120)

    def test_overload_is_one_large_assignment(self) -> None:
        """The overload names one assignment due four days out."""
        (found,) = extract([demo.overload_text(TODAY)], "overload", demo.TIMEZONE)
        self.assertEqual(found["due"], "2026-12-06T09:00")
        self.assertEqual(found["minutes"], demo.OVERLOAD_HOURS * 60)

    def test_calendar_has_events_on_the_right_weekdays(self) -> None:
        """Classes fall on Monday and Wednesday, the job on Tuesday and Thursday."""
        text = demo.calendar_text(TODAY)
        self.assertEqual(text.count("BEGIN:VEVENT"), 8)
        self.assertIn("DTSTART;TZID=America/New_York:20261202T100000", text)
        self.assertIn("DTSTART;TZID=America/New_York:20261203T140000", text)
        self.assertNotIn("20261204T", text)

    def test_write_inputs_creates_every_file_and_a_readable_pdf(self) -> None:
        """The PDF is the same syllabus as the text file."""
        files = demo.write_inputs(self.folder / "out", TODAY)
        for path in (
            files.syllabus_txt,
            files.syllabus_pdf,
            files.calendar,
            files.ambiguous,
            files.overload,
        ):
            self.assertGreater(path.stat().st_size, 0, path)
        pages = pdf_pages(files.syllabus_pdf.read_bytes())
        self.assertEqual(len(extract(pages, "pdf", demo.TIMEZONE)), 4)

    def test_fresh_databases_empty_the_files_but_keep_the_folder(self) -> None:
        """Only the three database files are removed from a reused folder."""
        keep = self.folder / "notes.txt"
        keep.write_text("keep", encoding="utf-8")
        (self.folder / "plans.sqlite3").write_text("old", encoding="utf-8")
        (self.folder / "plans.sqlite3-wal").write_text("old", encoding="utf-8")
        env = demo.fresh_databases(self.folder)
        self.assertEqual(
            sorted(env), ["DEADLINE_AGENT_DB", "DEADLINE_DB", "DEADLINE_PLAN_DB"]
        )
        self.assertEqual(len({*env.values()}), 3)
        self.assertTrue(keep.exists())
        self.assertFalse((self.folder / "plans.sqlite3").exists())
        self.assertFalse((self.folder / "plans.sqlite3-wal").exists())

    def test_prepare_points_the_environment_at_new_databases(self) -> None:
        """``prepare`` sets all three variables and writes inputs for the day."""
        prepared = demo.prepare(
            self.folder / "out", self.folder / "db", CLOCKS[0].astimezone(UTC)
        )
        self.assertEqual(prepared.today, TODAY)
        for name, value in prepared.env.items():
            self.assertEqual(os.environ[name], value)
        self.assertTrue(prepared.files.syllabus_pdf.exists())

    def test_workspace_tokens_are_valid_cookies(self) -> None:
        """Each fixed token passes the app's workspace-cookie check."""
        tokens = {demo.workspace_token(name) for name in demo.WORKSPACES}
        self.assertEqual(len(tokens), len(demo.WORKSPACES))
        for token in tokens:
            self.assertRegex(token, TOKEN)


class RehearsalTests(Folder):
    """All three scenarios hold at any time of day."""

    def run_at(self, now: datetime) -> list[demo.Check]:
        """Rehearse on fresh databases with the clock at ``now``."""
        prepared = demo.prepare(
            self.folder / "out", self.folder / "db", now.astimezone(UTC)
        )
        return demo.rehearse(prepared, now.astimezone(UTC))

    def test_every_scenario_passes_at_every_hour(self) -> None:
        """Feasible plan, replan with moves, flagged date and fixable overload."""
        for now in CLOCKS:
            with self.subTest(now=now.isoformat()):
                checks = self.run_at(now)
                self.assertEqual(len(checks), 11)
                failed = [f"{c.label}: {c.detail}" for c in checks if not c.passed]
                self.assertEqual(failed, [])

    def test_the_overload_asks_about_the_take_home_exam_first(self) -> None:
        """The email picker's default is the exam, and the endpoint agrees."""
        for now in CLOCKS:
            with self.subTest(now=now.isoformat()):
                moment = now.astimezone(UTC)
                prepared = demo.prepare(
                    self.folder / "out",
                    self.folder / f"db-{now.hour}-{now.day}",
                    moment,
                )
                demo.seed_workspaces(prepared, moment)
                client = demo.client_for("loaded")
                demo.confirm(
                    client, demo.parse_text(client, prepared.files.overload.read_text())
                )
                with demo.planning_clock(moment):
                    plan = demo.make_plan(client, prepared.today)
                titles = {
                    task["id"]: task["title"]
                    for task in client.get(f"{demo.INTAKE}/workspace").json()["tasks"]
                }
                self.assertEqual(plan["result"]["status"], "infeasible")
                self.assertEqual(
                    [titles[task_id] for task_id in plan["at_risk"]][:1],
                    ["Take-Home Exam"],
                )
                with patch.dict(
                    agent_app.dependency_overrides, {planning_time: frozen_at(moment)}
                ):
                    asked = TestClient(agent_app)
                    asked.cookies.set(COOKIE_NAME, demo.workspace_token("loaded"))
                    draft = asked.post(
                        "/api/agent/extension-draft",
                        json={
                            "task_id": plan["at_risk"][0],
                            **demo.window(prepared.today),
                        },
                        headers=demo.CSRF,
                    )
                self.assertEqual(draft.status_code, 200, draft.text)
                self.assertTrue(
                    draft.json()["subject"].startswith(
                        "Request for an extension: Take-Home Exam"
                    )
                )

    def test_clock_override_is_removed_after_seeding(self) -> None:
        """Seeding must not leave the planning clock frozen in the app."""
        self.run_at(CLOCKS[1])
        self.assertNotIn(planning_time, scheduling_app.dependency_overrides)

    def test_missed_workspace_starts_with_a_stale_approved_plan(self) -> None:
        """The seeded plan began yesterday and has partial progress logged."""
        now = CLOCKS[1].astimezone(UTC)
        prepared = demo.prepare(self.folder / "out", self.folder / "db", now)
        demo.seed_workspaces(prepared, now)
        client = demo.client_for("missed")
        plan = client.get(f"{demo.API}/versions/latest-approved").json()["plan"]
        self.assertEqual(plan["start_date"], "2026-12-03")
        tasks = client.get(f"{demo.INTAKE}/workspace").json()["tasks"]
        logged = {t["title"]: t["completed_minutes"] for t in tasks}
        self.assertEqual(logged["Problem Set 3"], demo.MISSED_LOGGED_MINUTES)
        fresh = demo.client_for("fresh")
        self.assertEqual(fresh.get(f"{demo.INTAKE}/workspace").json()["tasks"], [])
        limits = fresh.get(f"{demo.API}/constraints").json()
        self.assertEqual(limits["daily_max_minutes"], demo.DAILY_LIMIT_MINUTES)

    def test_seeded_work_is_stamped_with_the_frozen_clock(self) -> None:
        """Logged work lands on the --now date, not the host's real date."""
        now = datetime(2020, 3, 4, 15, 0, tzinfo=UTC)
        prepared = demo.prepare(self.folder / "out", self.folder / "db", now)
        demo.seed_workspaces(prepared, now)
        with database() as db:
            stamps = [r[0] for r in db.execute("SELECT recorded FROM intake_work")]
        self.assertTrue(stamps)
        for stamp in stamps:
            self.assertEqual(datetime.fromisoformat(stamp), now)

    def test_confirm_refuses_a_candidate_that_needs_review(self) -> None:
        """An ambiguous deadline cannot be saved until the student fixes it."""
        demo.prepare(self.folder / "out", self.folder / "db")
        client = TestClient(scheduling_app)
        candidates = demo.parse_text(client, demo.ambiguous_text())
        with self.assertRaises(demo.DemoError):
            demo.confirm(client, candidates)

    def test_failed_calls_name_the_route(self) -> None:
        """An API error becomes a DemoError that names the call and status."""
        demo.prepare(self.folder / "out", self.folder / "db")
        client = TestClient(scheduling_app)
        with self.assertRaisesRegex(demo.DemoError, "POST .* answered 422"):
            demo.reply(
                client.post(
                    f"{demo.INTAKE}/parse/text",
                    json={},
                    headers={"X-Requested-With": "deadline-rescue"},
                )
            )

    def test_empty_seed_plan_is_reported(self) -> None:
        """If the seeded plan has no draft, seeding stops with a clear error."""
        now = CLOCKS[1].astimezone(UTC)
        prepared = demo.prepare(self.folder / "out", self.folder / "db", now)
        with (
            patch.object(demo, "make_plan", return_value={"version_id": None}),
            self.assertRaisesRegex(demo.DemoError, "empty"),
        ):
            demo.seed_workspaces(prepared, now)


class PinningTests(unittest.TestCase):
    """Requests land in a seeded workspace whatever cookie the browser holds."""

    def cookie_for(
        self,
        query: bytes = b"",
        cookie: bytes | None = None,
        kind: str = "http",
        app_sets: list[bytes] | None = None,
    ) -> bytes | None:
        """Send one request through the wrapper and return its Cookie header.

        ``app_sets`` are Set-Cookie values the wrapped app itself answers with,
        as the real app does when it re-issues the workspace cookie.
        """
        seen: list[Scope] = []
        self.set_cookies: list[bytes] = []
        self.cache_controls: list[bytes] = []
        answered = [(b"set-cookie", value) for value in app_sets or []]

        async def app(scope: Scope, receive: Receive, send: Send) -> None:
            """Record the scope the wrapped app receives."""
            del receive
            seen.append(scope)
            await send(
                {"type": "http.response.start", "status": 200, "headers": answered}
            )
            await send({"type": "http.response.body", "body": b""})

        async def receive() -> Message:
            """Never called: the recording app does not read the body."""
            return {"type": "http.request"}

        async def send(message: Message) -> None:
            """Collect the Set-Cookie and Cache-Control headers of the response."""
            self.set_cookies += [
                v for k, v in message.get("headers", []) if k == b"set-cookie"
            ]
            self.cache_controls += [
                v for k, v in message.get("headers", []) if k == b"cache-control"
            ]

        headers = [(b"host", b"x")] + ([(b"cookie", cookie)] if cookie else [])
        scope: Scope = {"type": kind, "headers": headers, "query_string": query}
        asyncio.run(demo.DemoWorkspaces(app)(scope, receive, send))
        return dict(seen[0]["headers"]).get(b"cookie")

    def test_no_cookie_gets_the_default_workspace(self) -> None:
        """A first visit opens the fresh workspace."""
        want = f"dr_workspace={demo.workspace_token('fresh')}".encode()
        self.assertEqual(self.cookie_for(), want)

    def test_query_selects_a_workspace(self) -> None:
        """``?demo=missed`` overrides whatever the browser holds."""
        want = f"dr_workspace={demo.workspace_token('missed')}".encode()
        held = f"dr_workspace={demo.workspace_token('loaded')}".encode()
        self.assertEqual(self.cookie_for(b"demo=missed", held), want)

    def test_query_also_sets_the_cookie_on_the_response(self) -> None:
        """The static page sets no cookie, so the wrapper must set it."""
        self.cookie_for(b"demo=loaded")
        token = demo.workspace_token("loaded").encode()
        self.assertEqual(len(self.set_cookies), 1)
        self.assertTrue(self.set_cookies[0].startswith(b"dr_workspace=" + token))
        self.assertIn(b"HttpOnly", self.set_cookies[0])
        self.cookie_for()
        self.assertEqual(self.set_cookies, [])

    def test_workspace_pages_are_never_cached(self) -> None:
        """A cached ``?demo=`` page would skip Set-Cookie when it is reopened.

        The browser would then keep the previous workspace's cookie, so
        reopening scenario 1 after scenario 3 showed scenario 3.
        """
        self.cookie_for(b"demo=fresh")
        self.assertEqual(self.cache_controls, [b"no-store"])
        self.cookie_for()
        self.assertEqual(self.cache_controls, [])

    def test_api_answers_never_reset_the_workspace_cookie(self) -> None:
        """Only a ``?demo=`` page sets the workspace cookie.

        The app re-issues the cookie on every API answer. A request the previous
        page sent before the presenter switched scenarios could then land after
        the new page's Set-Cookie and put the browser back in the old workspace.
        """
        old = f"dr_workspace={demo.workspace_token('fresh')}; Path=/".encode()
        self.cookie_for(app_sets=[old, b"other=1; Path=/"])
        self.assertEqual(self.set_cookies, [b"other=1; Path=/"])
        self.cookie_for(b"demo=loaded", app_sets=[old])
        token = demo.workspace_token("loaded").encode()
        self.assertEqual(len(self.set_cookies), 1)
        self.assertTrue(self.set_cookies[0].startswith(b"dr_workspace=" + token))

    def test_held_demo_cookie_is_kept(self) -> None:
        """API calls without the query stay in the workspace the page opened."""
        held = f"a=1; dr_workspace={demo.workspace_token('loaded')}".encode()
        self.assertEqual(
            self.cookie_for(cookie=held),
            f"dr_workspace={demo.workspace_token('loaded')}".encode(),
        )

    def test_foreign_cookie_and_unknown_query_are_replaced(self) -> None:
        """A stale cookie or an unknown name falls back to the default."""
        want = f"dr_workspace={demo.workspace_token('fresh')}".encode()
        self.assertEqual(self.cookie_for(cookie=b"dr_workspace=" + b"a" * 43), want)
        self.assertEqual(self.cookie_for(b"demo=nope"), want)

    def test_other_scope_types_pass_through(self) -> None:
        """Non-HTTP scopes (lifespan) are not touched."""
        self.assertIsNone(self.cookie_for(kind="lifespan"))


class CommandTests(Folder):
    """The command line prepares, rehearses and serves."""

    def run_main(self, *args: str) -> tuple[int, str, str]:
        """Run ``main`` with output captured, in the scratch folder."""
        out, err = io.StringIO(), io.StringIO()
        flags = [
            "--output",
            str(self.folder / "out"),
            "--db-dir",
            str(self.folder / "db"),
        ]
        with redirect_stdout(out), redirect_stderr(err):
            code = demo.main([*flags, *args])
        return code, out.getvalue(), err.getvalue()

    def test_default_prints_urls_and_file_paths(self) -> None:
        """Without flags the command writes inputs and lists what to open."""
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": ""}):
            code, out, _ = self.run_main("--port", "8123")
        self.assertEqual(code, 0)
        self.assertIn("http://127.0.0.1:8123/?demo=missed", out)
        self.assertIn(str(self.folder / "out" / "syllabus.pdf"), out)
        self.assertIn("Settings → Assistant", out)

    def test_describe_ignores_server_keys(self) -> None:
        """Chat uses the presenter's own key, so server keys change nothing."""
        prepared = demo.prepare(self.folder / "out", self.folder / "db")
        server = {"GEMINI_API_KEY": "secret-value", "OPENROUTER_API_KEY": "other"}
        with patch.dict(os.environ, server):
            text = demo.describe(prepared, "127.0.0.1", 8000)
        self.assertIn("paste your own Gemini or OpenRouter key", text)
        self.assertNotIn("secret-value", text)
        self.assertNotIn("configured", text)

    def test_rehearse_reports_pass(self) -> None:
        """A rehearsal prints one PASS line per expectation and exits 0."""
        code, out, _ = self.run_main("--rehearse")
        self.assertEqual(code, 0)
        self.assertEqual(out.count("PASS"), 11)
        self.assertNotIn("FAIL", out)

    def test_rehearse_fails_when_an_expectation_fails(self) -> None:
        """Any failed check makes the exit status nonzero."""
        bad = [demo.Check("x", False, "why")]
        with patch.object(demo, "rehearse", return_value=bad):
            code, out, _ = self.run_main("--rehearse")
        self.assertEqual(code, 1)
        self.assertIn("FAIL  x", out)

    def test_serve_runs_uvicorn_around_the_pinning_wrapper(self) -> None:
        """``--serve`` seeds, prints the URLs and starts the server."""
        built = self.folder / "root"
        (built / "ui" / "dist").mkdir(parents=True)
        (built / "ui" / "dist" / "index.html").write_text("<html>", encoding="utf-8")
        with (
            patch.object(demo, "ROOT", built),
            patch.object(uvicorn, "run") as run,
        ):
            code, out, err = self.run_main("--serve", "--port", "8124")
        self.assertEqual(code, 0, err)
        self.assertIn("/?demo=loaded", out)
        (wrapper,), options = run.call_args
        self.assertIsInstance(wrapper, demo.DemoWorkspaces)
        self.assertEqual((options["host"], options["port"]), ("127.0.0.1", 8124))

    def test_serve_now_freezes_seed_and_planner_clock(self) -> None:
        """``--now`` dates the inputs and pins the planner to that instant."""
        built = self.folder / "root"
        (built / "ui" / "dist").mkdir(parents=True)
        (built / "ui" / "dist" / "index.html").write_text("<html>", encoding="utf-8")
        frozen = datetime(2026, 12, 7, 10, tzinfo=ZoneInfo("America/New_York"))
        seen: list[datetime] = []

        def capture(*_: object, **__: object) -> None:
            """Record the planner's clock while the server would be running."""
            seen.append(scheduling_app.dependency_overrides[planning_time]())

        try:
            with (
                patch.object(demo, "ROOT", built),
                patch.object(uvicorn, "run", side_effect=capture),
            ):
                code, _, err = self.run_main(
                    "--serve", "--now", "2026-12-07T10:00:00-05:00"
                )
        finally:
            scheduling_app.dependency_overrides.pop(planning_time, None)
        self.assertEqual(code, 0, err)
        self.assertEqual(seen, [frozen])
        syllabus = (self.folder / "out" / "syllabus.txt").read_text("utf-8")
        self.assertIn("Problem Set 3 due December 10, 2026", syllabus)

    def test_now_needs_a_utc_offset(self) -> None:
        """A naive ``--now`` is rejected rather than read in the local zone."""
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            demo.parser().parse_args(["--now", "2026-12-07T10:00:00"])

    def test_serve_needs_a_built_ui(self) -> None:
        """Without ``ui/dist`` the command stops with the fix to run."""
        with patch.object(demo, "ROOT", self.folder):
            code, _, err = self.run_main("--serve")
        self.assertEqual(code, 1)
        self.assertIn("npm run build", err)


if __name__ == "__main__":
    unittest.main()
