"""HTTP tests for generating workspace-scoped scheduling drafts."""

import os
import tempfile
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from icalendar import Calendar, Event

from intake.api import COOKIE_NAME
from intake.tests.inline_sandbox import use_inline_sandbox
from scheduling.api import app, planning_time
from scheduling.checkins import session_blocks
from scheduling.constraints import StudentConstraints
from scheduling.models import Session, TimeInterval
from scheduling.plan_store import PlanStore
from scheduling.solver import SolveResult, SolveStatus
from scheduling.validation import Violation, ViolationCode

ZONE = "America/New_York"
NOW = datetime(2026, 11, 25, 14, tzinfo=UTC)
PREVIEW = {"start_date": "2026-11-25", "timezone": ZONE}
LATEST_APPROVAL = "/api/scheduling/versions/latest-approved"
ASSIGNMENT_ID = "fd24e7ba-1d9c-4c55-bfa9-c8042ee23a01"
OUTSIDE_ID = "43c1c4f4-5bd4-44a0-abfa-795e77d78002"
CALENDAR = (
    b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Scheduling Test//EN\r\n"
    b"BEGIN:VEVENT\r\nUID:busy\r\nDTSTAMP:20261125T140000Z\r\n"
    b"DTSTART:20261125T143000Z\r\nDTEND:20261125T150000Z\r\n"
    b"END:VEVENT\r\nEND:VCALENDAR\r\n"
)


def task(task_id: str, due: str) -> dict[str, str | int]:
    """Build the existing intake confirmation payload for one assignment."""
    return {
        "id": task_id,
        "title": "Lab report",
        "course": "CHEM 101",
        "due": due,
        "minutes": 90,
        "priority": "normal",
        "source": "assignment.pdf",
        "page": 1,
        "excerpt": "Private source passage",
    }


class PreviewApiTests(unittest.TestCase):
    """Run the combined app against an isolated SQLite workspace."""

    def setUp(self) -> None:
        """Use a fixed server clock and a database created for each test."""
        use_inline_sandbox(self)
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.plan_path = Path(self.folder.name) / "plans.sqlite3"
        environment = patch.dict(
            os.environ,
            DEADLINE_DB=str(Path(self.folder.name) / "workspace.sqlite3"),
            DEADLINE_PLAN_DB=str(self.plan_path),
        )
        environment.start()
        self.addCleanup(environment.stop)
        clock = patch.dict(app.dependency_overrides, {planning_time: lambda: NOW})
        clock.start()
        self.addCleanup(clock.stop)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def confirm(self, *tasks: dict[str, str | int]) -> None:
        """Save reviewed intake assignments in the current workspace."""
        self.client.post(
            "/api/intake/confirm", json={"timezone": ZONE, "tasks": tasks}
        ).raise_for_status()

    def draft(self, due: str = "2026-11-25T10:30:00") -> str:
        """Create a nonempty draft with the selected deadline."""
        self.confirm(task(ASSIGNMENT_ID, due))
        response = self.client.post("/api/scheduling/preview", json=PREVIEW)
        response.raise_for_status()
        version_id: str = response.json()["version_id"]
        self.assertTrue(version_id)
        return version_id

    def import_busy(self, calendar: bytes = CALENDAR) -> None:
        """Import busy intervals in the selected workspace window."""
        self.client.post(
            "/api/intake/calendar",
            data={"timezone": ZONE, "start": PREVIEW["start_date"]},
            files={"file": ("classes.ics", calendar, "text/calendar")},
        ).raise_for_status()

    def import_busy_at(self, block: Session) -> None:
        """Import a calendar that conflicts with an exact planned block."""
        calendar = Calendar()
        calendar.add("prodid", "-//Scheduling Test//EN")
        calendar.add("version", "2.0")
        event = Event()
        event.add("uid", "conflict")
        event.add("dtstart", block.start)
        event.add("dtend", block.end)
        calendar.add_component(event)
        self.import_busy(bytes(calendar.to_ical()))

    def exported_events(self, path: str, expected: tuple[Session, ...]) -> list[Event]:
        """Read an approved calendar and check the exact stored time blocks."""
        response = self.client.get(path + "/calendar.ics")
        response.raise_for_status()
        events = cast(
            "list[Event]", Calendar.from_ical(response.content).walk("VEVENT")
        )
        self.assertEqual(
            [(event.decoded("DTSTART"), event.decoded("DTEND")) for event in events],
            [(s.start, s.end) for s in session_blocks(expected)],
        )
        return events

    def test_preview_uses_confirmed_tasks_and_busy_times(self) -> None:
        """Return an effective schedule based on the workspace's stored input."""
        self.confirm(
            task(ASSIGNMENT_ID, "2026-11-25T11:00:00"),
            task(OUTSIDE_ID, "2026-11-24T11:00:00"),
        )
        self.import_busy()
        response = self.client.post("/api/scheduling/preview", json=PREVIEW)
        self.assertEqual(response.status_code, 200)
        preview = response.json()
        self.assertEqual(preview["start_date"], PREVIEW["start_date"])
        self.assertEqual(preview["timezone"], ZONE)
        self.assertEqual(preview["excluded_task_ids"], [OUTSIDE_ID])
        self.assertEqual(preview["result"]["status"], "feasible")
        version = PlanStore(self.plan_path).get(
            self.client.cookies[COOKIE_NAME], preview["version_id"]
        )
        assert version is not None
        self.assertIsNone(version.approved_at)
        self.assertEqual(version.titles, ((ASSIGNMENT_ID, "Lab report"),))
        sessions = preview["result"]["sessions"]
        self.assertEqual([item["task_id"] for item in sessions], [ASSIGNMENT_ID] * 3)
        self.assertEqual(
            [datetime.fromisoformat(item["start"]) for item in sessions],
            [NOW, NOW.replace(hour=15), NOW.replace(hour=15, minute=30)],
        )
        self.assertNotIn("Private source passage", response.text)

    def test_preview_gives_work_due_after_the_window_a_head_start(self) -> None:
        """Work due in four weeks gets its fair share now, and says so."""
        self.confirm(task(OUTSIDE_ID, "2026-12-23T11:00:00"))
        response = self.client.post("/api/scheduling/preview", json=PREVIEW)
        self.assertEqual(response.status_code, 200)
        preview = response.json()
        self.assertEqual(preview["excluded_task_ids"], [])
        self.assertEqual(preview["result"]["status"], "feasible")
        sessions = preview["result"]["sessions"]
        # About half of the four weeks lies in this window: 2 of 3 blocks.
        self.assertEqual([item["task_id"] for item in sessions], [OUTSIDE_ID] * 2)
        self.assertEqual(
            preview["explanation"],
            "A head start on Lab report, due Wed, Dec 23: 1 hour of its 1 hour "
            "30 minutes in these two weeks, its fair share of the time until then.",
        )

    def test_preview_is_isolated_between_browser_workspaces(self) -> None:
        """Another browser session receives only its own saved inputs."""
        self.confirm(task(ASSIGNMENT_ID, "2026-11-25T11:00:00"))
        with TestClient(app) as other:
            response = other.post("/api/scheduling/preview", json=PREVIEW)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["result"]["sessions"], [])
        self.assertIsNone(response.json()["version_id"])
        self.assertNotIn(ASSIGNMENT_ID, response.text)

    def test_does_not_take_client_supplied_workspace_or_clock(self) -> None:
        """Reject request fields reserved for the server."""
        for field, value in (("owner", "workspace-a"), ("now", NOW.isoformat())):
            with self.subTest(field=field):
                response = self.client.post(
                    "/api/scheduling/preview", json={**PREVIEW, field: value}
                )
                self.assertEqual(response.status_code, 422)

    def test_invalid_time_zone_returns_a_client_error(self) -> None:
        """Malformed settings do not trigger an unhandled scheduler error."""
        response = self.client.post(
            "/api/scheduling/preview", json={**PREVIEW, "timezone": "Invalid/Zone"}
        )
        self.assertEqual(response.status_code, 422)
        self.assertIn("IANA time zone", response.json()["detail"])

    def test_pseudo_time_zones_are_rejected(self) -> None:
        """Names zoneinfo can load but that are not IANA zones return 422."""
        for zone in ("localtime", "Factory", "posixrules"):
            with self.subTest(zone=zone):
                response = self.client.post(
                    "/api/scheduling/preview", json={**PREVIEW, "timezone": zone}
                )
                self.assertEqual(response.status_code, 422)
                self.assertIn("IANA time zone", response.json()["detail"])

    def test_solver_timeout_stays_unresolved_in_the_response(self) -> None:
        """Preserve the distinction between a timeout and a proven infeasibility."""
        with patch(
            "scheduling.api.solve_schedule",
            return_value=SolveResult(SolveStatus.UNRESOLVED, "UNKNOWN"),
        ):
            response = self.client.post("/api/scheduling/preview", json=PREVIEW)
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["version_id"])
        self.assertEqual(
            response.json()["result"],
            {
                "status": "unresolved",
                "solver_status": "UNKNOWN",
                "sessions": [],
                "violations": [],
                "shortfalls": [],
            },
        )

    def test_move_previews_conflicts_and_saves_only_on_confirm(self) -> None:
        """Validate the full block and only save an explicitly confirmed move."""
        self.import_busy()
        version = self.draft(due="2026-11-25T12:00:00")
        path = f"/api/scheduling/versions/{version}"
        self.client.post(path + "/approve").raise_for_status()
        owner = self.client.cookies[COOKIE_NAME]
        store = PlanStore(self.plan_path)
        original = store.get(owner, version)
        assert original is not None
        first, second = session_blocks(original.sessions)
        self.assertEqual(second.end - second.start, timedelta(hours=1))
        selection = {
            "task_id": second.task_id,
            "source_start": second.start.isoformat(),
            "source_end": second.end.isoformat(),
        }

        busy = self.client.post(
            path + "/move",
            json={**selection, "target_start": "2026-11-25T14:30:00Z"},
        )
        busy.raise_for_status()
        self.assertEqual(busy.json(), {"conflicts": ["busy"], "draft": None})
        late = self.client.post(
            path + "/move",
            json={**selection, "target_start": "2026-11-25T16:30:00Z", "confirm": True},
        )
        late.raise_for_status()
        self.assertEqual(late.json(), {"conflicts": ["deadline"], "draft": None})

        move = {**selection, "target_start": "2026-11-25T16:00:00Z"}
        checked = self.client.post(path + "/move", json=move)
        checked.raise_for_status()
        self.assertEqual(checked.json(), {"conflicts": [], "draft": None})

        with patch.dict(
            app.dependency_overrides,
            {planning_time: lambda: second.start + timedelta(minutes=1)},
        ):
            expired = self.client.post(path + "/move", json={**move, "confirm": True})
            self.assertEqual(expired.status_code, 409)

        saved = self.client.post(path + "/move", json={**move, "confirm": True})
        saved.raise_for_status()
        draft = saved.json()["draft"]
        changed = store.get(owner, draft["version_id"])
        assert changed is not None
        self.assertIsNone(changed.approved_at)
        self.assertEqual(
            session_blocks(changed.sessions),
            [
                first,
                Session(
                    second.task_id, NOW + timedelta(hours=2), NOW + timedelta(hours=3)
                ),
            ],
        )
        self.assertEqual(len(draft["changes"]["moved"]), 2)
        self.assertEqual(
            self.client.get(LATEST_APPROVAL).json()["plan"]["version_id"], version
        )

    def test_slot_options_preserve_duration_and_require_confirmation(self) -> None:
        """Return clear runs only and save the selected run as a new draft."""
        self.import_busy()
        version = self.draft(due="2026-11-25T12:00:00")
        owner = self.client.cookies[COOKIE_NAME]
        store = PlanStore(self.plan_path)
        original = store.get(owner, version)
        assert original is not None
        first, second = session_blocks(original.sessions)
        path = f"/api/scheduling/versions/{version}/slot-options"
        source = {"task_id": second.task_id, "start": second.start.isoformat()}
        listing = self.client.post(path, json=source)
        listing.raise_for_status()
        self.assertEqual(len(store.history(owner)), 1)
        options = listing.json()["options"]
        self.assertNotIn(
            "2026-11-25T14:30:00Z", [o["session"]["start"] for o in options]
        )
        self.assertEqual(len(options), 2)
        chosen = options[-1]["session"]
        kept = self.client.post(
            path,
            json={**source, "target": chosen["start"], "target_end": chosen["end"]},
        )
        kept.raise_for_status()
        saved = store.get(owner, kept.json()["draft"]["version_id"])
        assert saved is not None
        self.assertEqual(
            session_blocks(saved.sessions),
            [
                first,
                Session(
                    second.task_id,
                    datetime.fromisoformat(chosen["start"]),
                    datetime.fromisoformat(chosen["end"]),
                ),
            ],
        )

    def test_missed_slot_preview_relocates_a_block_and_keeps_the_approval(self) -> None:
        """Require a missed check-in and keep all work when bumping a block."""
        self.confirm(
            {**task(ASSIGNMENT_ID, "2026-11-25T10:00:00"), "minutes": 30},
            {**task(OUTSIDE_ID, "2026-11-25T11:00:00"), "minutes": 30},
        )
        planned = self.client.post("/api/scheduling/preview", json=PREVIEW).json()
        version = planned["version_id"]
        path = f"/api/scheduling/versions/{version}"
        self.client.post(path + "/approve").raise_for_status()
        old, other = planned["result"]["sessions"]
        source = {"task_id": old["task_id"], "start": old["start"], "recover": True}
        now = datetime.fromisoformat(old["end"])
        with patch.dict(app.dependency_overrides, {planning_time: lambda: now}):
            self.assertEqual(
                self.client.post(path + "/slot-options", json=source).status_code, 409
            )
            self.client.post(
                path + "/checkins",
                json={
                    "task_id": old["task_id"],
                    "start": old["start"],
                    "outcome": "missed",
                },
            ).raise_for_status()
            listing = self.client.post(path + "/slot-options", json=source)
            listing.raise_for_status()
            choice = next(
                option for option in listing.json()["options"] if option["relocation"]
            )
            self.assertEqual(choice["relocation"]["previous"], other)
            saved = self.client.post(
                path + "/slot-options",
                json={
                    **source,
                    "target": choice["session"]["start"],
                    "target_end": choice["session"]["end"],
                    "relocated_to": choice["relocation"]["current"]["start"],
                },
            )
            saved.raise_for_status()
            self.assertEqual(
                saved.json()["draft"]["result"]["sessions"],
                [choice["session"], choice["relocation"]["current"]],
            )
            self.assertEqual(
                self.client.get(LATEST_APPROVAL).json()["plan"]["version_id"], version
            )

    def test_pins_survive_replanning_and_report_a_busy_time_conflict(self) -> None:
        """Hold every half-hour in a pinned run until the student releases it."""
        version = self.draft(due="2026-11-26T17:00:00")
        owner = self.client.cookies[COOKIE_NAME]
        store = PlanStore(self.plan_path)
        original = store.get(owner, version)
        assert original is not None
        source = session_blocks(original.sessions)[0]
        pin = {
            "version_id": version,
            "task_id": source.task_id,
            "start": source.start.isoformat(),
            "enabled": True,
        }
        endpoint = "/api/scheduling/pins"
        self.client.put(endpoint, json=pin).raise_for_status()
        self.assertEqual(len(self.client.get(endpoint).json()["pins"]), 1)
        self.assertEqual(len(store.history(owner)), 1)
        with TestClient(app) as another:
            self.assertEqual(another.get(endpoint).json()["pins"], [])
            self.assertEqual(another.put(endpoint, json=pin).status_code, 404)

        replan = f"/api/scheduling/versions/{version}/replan"
        revised = self.client.post(replan, json=PREVIEW)
        revised.raise_for_status()
        stored = store.get(owner, revised.json()["version_id"])
        assert stored is not None
        self.assertIn(source, session_blocks(stored.sessions))

        self.import_busy_at(source)
        result = self.client.post(replan, json=PREVIEW).json()
        self.assertIsNone(result["version_id"])
        self.assertEqual(result["result"]["solver_status"], "PIN_CONFLICT")
        self.assertTrue(
            any(
                issue["task_id"] == source.task_id
                and issue["code"] == "busy"
                and datetime.fromisoformat(issue["session"]["start"]) == source.start
                for issue in result["result"]["violations"]
            )
        )
        self.client.put(endpoint, json={**pin, "enabled": False}).raise_for_status()
        self.assertEqual(self.client.get(endpoint).json()["pins"], [])
        self.assertTrue(self.client.post(replan, json=PREVIEW).json()["version_id"])

    def test_preview_link_orders_the_work_and_leaves_workspace_unchanged(self) -> None:
        """Review a plan respecting the proposed step order before saving links."""
        self.confirm(
            {**task(ASSIGNMENT_ID, "2026-11-26T17:00:00"), "minutes": 30},
            {**task(OUTSIDE_ID, "2026-11-25T12:00:00"), "minutes": 30},
        )
        preview = self.client.post("/api/scheduling/preview", json=PREVIEW).json()
        version = preview["version_id"]
        path = f"/api/scheduling/versions/{version}"
        endpoint = path + "/preview-link"
        link = {"earlier": ASSIGNMENT_ID, "later": OUTSIDE_ID}
        before = self.client.get("/api/intake/workspace").json()
        response = self.client.post(endpoint, json=link)
        response.raise_for_status()
        answer = response.json()
        proposal = answer["preview"]
        self.assertEqual(proposal["status"], "fits")
        self.assertEqual(
            [row["task_id"] for row in proposal["sessions"]],
            [ASSIGNMENT_ID, OUTSIDE_ID],
        )
        self.assertLessEqual(
            proposal["sessions"][0]["end"], proposal["sessions"][1]["start"]
        )
        self.assertEqual(self.client.get("/api/intake/workspace").json(), before)
        pinned = preview["result"]["sessions"][-1]
        pin = {
            "version_id": version,
            "task_id": pinned["task_id"],
            "start": pinned["start"],
            "enabled": True,
        }
        pins = "/api/scheduling/pins"
        self.client.put(pins, json=pin).raise_for_status()
        confirm = {**link, "revision": answer["revision"], "status": "fits"}
        applied = path + "/apply-link"
        self.assertEqual(self.client.post(applied, json=confirm).status_code, 409)
        self.assertEqual(
            self.client.get("/api/intake/workspace").json()["tasks"], before["tasks"]
        )
        self.client.put(pins, json={**pin, "enabled": False}).raise_for_status()
        response = self.client.post(applied, json=confirm)
        response.raise_for_status()
        self.assertEqual(response.json(), "fits")
        updated = self.client.get("/api/intake/workspace").json()["tasks"]
        self.assertEqual(
            next(row for row in updated if row["id"] == OUTSIDE_ID)["prerequisites"],
            [ASSIGNMENT_ID],
        )
        reverse = {"earlier": OUTSIDE_ID, "later": ASSIGNMENT_ID}
        self.assertEqual(self.client.post(endpoint, json=reverse).status_code, 422)

    def test_link_confirmation_preserves_the_previewed_triage_mode(self) -> None:
        """Require the same choice when a link means some work cannot fit."""
        self.confirm(
            {**task(ASSIGNMENT_ID, "2026-11-26T17:00:00"), "minutes": 30},
            {**task(OUTSIDE_ID, "2026-11-25T09:30:00"), "minutes": 30},
        )
        baseline = self.client.post("/api/scheduling/preview", json=PREVIEW)
        baseline.raise_for_status()
        path = f"/api/scheduling/versions/{baseline.json()['version_id']}"
        link = {"earlier": ASSIGNMENT_ID, "later": OUTSIDE_ID}
        preview = self.client.post(path + "/preview-link", json=link)
        preview.raise_for_status()
        answer = preview.json()
        self.assertEqual(answer["preview"]["status"], "triage")
        confirm = {**link, "revision": answer["revision"]}
        self.assertEqual(
            self.client.post(
                path + "/apply-link", json={**confirm, "status": "fits"}
            ).status_code,
            409,
        )
        response = self.client.post(
            path + "/apply-link", json={**confirm, "status": "triage"}
        )
        response.raise_for_status()
        self.assertEqual(response.json(), "triage")
        updated = self.client.post(path + "/replan", json={**PREVIEW, "triage": True})
        updated.raise_for_status()
        self.assertEqual(updated.json()["result"]["status"], "triage")

    def test_link_confirmation_rechecks_limits_at_the_write_boundary(self) -> None:
        """An edit between solving and taking the lock stops the link save."""
        self.confirm(
            {**task(ASSIGNMENT_ID, "2026-11-26T17:00:00"), "minutes": 30},
            {**task(OUTSIDE_ID, "2026-11-25T12:00:00"), "minutes": 30},
        )
        baseline = self.client.post("/api/scheduling/preview", json=PREVIEW)
        baseline.raise_for_status()
        path = f"/api/scheduling/versions/{baseline.json()['version_id']}"
        link = {"earlier": ASSIGNMENT_ID, "later": OUTSIDE_ID}
        response = self.client.post(path + "/preview-link", json=link)
        response.raise_for_status()
        preview = response.json()
        self.assertEqual(preview["preview"]["status"], "fits")
        hold = PlanStore.hold_planning_controls

        @contextmanager
        def change_limits(
            store: PlanStore, owner: str, now: datetime
        ) -> Iterator[tuple[StudentConstraints | None, tuple[Session, ...]]]:
            store.update_constraints(
                owner, lambda _: StudentConstraints(daily_max_minutes=0)
            )
            with hold(store, owner, now) as controls:
                yield controls

        with patch.object(PlanStore, "hold_planning_controls", change_limits):
            applied = self.client.post(
                path + "/apply-link",
                json={**link, "revision": preview["revision"], "status": "fits"},
            )
        self.assertEqual(applied.status_code, 409)
        rows = self.client.get("/api/intake/workspace").json()["tasks"]
        self.assertEqual(
            next(row for row in rows if row["id"] == OUTSIDE_ID)["prerequisites"],
            [],
        )

    def test_link_preview_can_preserve_a_pin_in_a_partial_plan(self) -> None:
        """Offer a valid partial preview when a pin only blocks a full plan."""
        self.confirm(
            {**task(ASSIGNMENT_ID, "2026-11-26T17:00:00"), "minutes": 30},
            {**task(OUTSIDE_ID, "2026-11-25T09:30:00"), "minutes": 30},
        )
        baseline = self.client.post("/api/scheduling/preview", json=PREVIEW)
        baseline.raise_for_status()
        draft = baseline.json()
        pinned = draft["result"]["sessions"][0]
        self.assertEqual(pinned["task_id"], OUTSIDE_ID)
        self.client.put(
            "/api/scheduling/pins",
            json={
                "version_id": draft["version_id"],
                "task_id": OUTSIDE_ID,
                "start": pinned["start"],
                "enabled": True,
            },
        ).raise_for_status()
        version = draft["version_id"]
        response = self.client.post(
            f"/api/scheduling/versions/{version}/preview-link",
            json={"earlier": ASSIGNMENT_ID, "later": OUTSIDE_ID},
        )
        response.raise_for_status()
        preview = response.json()["preview"]
        self.assertEqual(preview["status"], "triage")
        self.assertIn(pinned, preview["sessions"])
        self.assertEqual(
            [shortfall["task_id"] for shortfall in preview["shortfalls"]],
            [ASSIGNMENT_ID],
        )

    def test_early_checkin_releases_the_pinned_run(self) -> None:
        """An answered run stops reserving future work even before its start."""
        with patch.dict(
            app.dependency_overrides,
            {planning_time: lambda: NOW - timedelta(minutes=10)},
        ):
            version = self.draft()
            original = PlanStore(self.plan_path).get(
                self.client.cookies[COOKIE_NAME], version
            )
            assert original is not None
            source = session_blocks(original.sessions)[0]
            pin = {
                "version_id": version,
                "task_id": source.task_id,
                "start": source.start.isoformat(),
                "enabled": True,
            }
            endpoint = "/api/scheduling/pins"
            path = f"/api/scheduling/versions/{version}"
            self.client.put(endpoint, json=pin).raise_for_status()
            self.client.post(path + "/approve").raise_for_status()
            receipt = self.client.post(
                path + "/checkins",
                json={
                    "task_id": source.task_id,
                    "start": pin["start"],
                    "outcome": "done",
                },
            )
            receipt.raise_for_status()
            self.assertEqual(receipt.json()["logged_minutes"], 90)
            self.assertEqual(self.client.get(endpoint).json()["pins"], [])
            self.assertEqual(self.client.put(endpoint, json=pin).status_code, 409)
            updated = self.client.post(path + "/replan", json=PREVIEW)
            updated.raise_for_status()
            self.assertEqual(updated.json()["result"]["status"], "feasible")

    def test_checkin_keeps_the_shifted_pin_from_another_version(self) -> None:
        """Checking in a different run leaves the overlapping future pin intact."""
        self.confirm({**task(ASSIGNMENT_ID, "2026-11-26T17:00:00"), "minutes": 180})
        preview = self.client.post("/api/scheduling/preview", json=PREVIEW)
        preview.raise_for_status()
        store = PlanStore(self.plan_path)
        original = store.get(
            self.client.cookies[COOKIE_NAME], preview.json()["version_id"]
        )
        assert original is not None

        def draft(offset: int) -> str:
            sessions = tuple(
                Session(
                    ASSIGNMENT_ID,
                    NOW + timedelta(minutes=start),
                    NOW + timedelta(minutes=start + 30),
                )
                for start in (offset, offset + 30, offset + 60, 180, 210, 240)
            )
            return store.save_draft(
                replace(original, version_id=uuid4().hex, sessions=sessions)
            ).version_id

        old = draft(0)
        shifted = draft(30)
        path = f"/api/scheduling/versions/{old}"
        self.client.post(path + "/approve").raise_for_status()
        pins = "/api/scheduling/pins"
        saved = self.client.put(
            pins,
            json={
                "version_id": shifted,
                "task_id": ASSIGNMENT_ID,
                "start": (NOW + timedelta(minutes=30)).isoformat(),
                "enabled": True,
            },
        )
        saved.raise_for_status()
        receipt = self.client.post(
            path + "/checkins",
            json={
                "task_id": ASSIGNMENT_ID,
                "start": NOW.isoformat(),
                "outcome": "done",
            },
        )
        receipt.raise_for_status()
        self.assertEqual(receipt.json()["logged_minutes"], 90)
        self.assertEqual(self.client.get(pins).json(), saved.json())

    def test_move_checks_ownership_source_and_current_inputs(self) -> None:
        """Use an exact session from a current version owned by this workspace."""
        version = self.draft(due="2026-11-26T12:00:00")
        path = f"/api/scheduling/versions/{version}/move"
        owner = self.client.cookies[COOKIE_NAME]
        original = PlanStore(self.plan_path).get(owner, version)
        assert original is not None
        source = session_blocks(original.sessions)[0]
        move = {
            "task_id": source.task_id,
            "source_start": source.start.isoformat(),
            "source_end": source.end.isoformat(),
            "target_start": "2026-11-25T16:00:00Z",
            "confirm": True,
        }
        with TestClient(app) as another:
            self.assertEqual(another.post(path, json=move).status_code, 404)
        self.assertEqual(
            self.client.post(
                path,
                json={
                    **move,
                    "source_end": (source.start + timedelta(minutes=30)).isoformat(),
                },
            ).status_code,
            409,
        )
        self.confirm(task(ASSIGNMENT_ID, "2026-11-26T11:00:00"))
        self.assertEqual(self.client.post(path, json=move).status_code, 409)

    def test_explicit_approval_applies_only_to_the_selected_version(self) -> None:
        """Return a server-timestamped receipt and keep later drafts unapproved."""
        revision = self.draft()
        endpoint = f"/api/scheduling/versions/{revision}/approve"
        result = self.client.post(endpoint)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["version_id"], revision)
        self.assertEqual(datetime.fromisoformat(result.json()["approved_at"]), NOW)
        with patch.dict(
            app.dependency_overrides,
            {planning_time: lambda: NOW + timedelta(minutes=1)},
        ):
            self.assertEqual(self.client.post(endpoint).json(), result.json())

        new = self.draft()
        self.assertNotEqual(new, revision)
        store = PlanStore(self.plan_path)
        owner = self.client.cookies[COOKIE_NAME]
        earlier, later = store.get(owner, revision), store.get(owner, new)
        assert earlier is not None
        assert later is not None
        self.assertEqual(earlier.approved_at, NOW)
        self.assertIsNone(later.approved_at)

    def test_another_workspace_cannot_approve_a_version(self) -> None:
        """Unknown and cross-workspace version IDs return the same status."""
        revision = self.draft()
        with TestClient(app) as other:
            response = other.post(f"/api/scheduling/versions/{revision}/approve")
        self.assertEqual(response.status_code, 404)
        plan = PlanStore(self.plan_path).get(self.client.cookies[COOKIE_NAME], revision)
        assert plan is not None
        self.assertIsNone(plan.approved_at)

    def test_workspace_edits_require_a_fresh_draft(self) -> None:
        """Changes to confirmed tasks and busy times stale an earlier draft."""
        revision = self.draft()
        changed = task(ASSIGNMENT_ID, "2026-11-25T10:30:00")
        changed["minutes"] = 30
        self.confirm(changed)
        self.assertEqual(
            self.client.post(
                f"/api/scheduling/versions/{revision}/approve"
            ).status_code,
            409,
        )

        revision = self.draft()
        self.client.post(
            "/api/intake/calendar",
            data={"timezone": ZONE, "start": PREVIEW["start_date"]},
            files={"file": ("classes.ics", CALENDAR, "text/calendar")},
        ).raise_for_status()
        response = self.client.post(f"/api/scheduling/versions/{revision}/approve")
        self.assertEqual(response.status_code, 409)
        self.assertIn("inputs changed", response.json()["detail"])

    def test_unapproved_draft_cannot_start_in_the_past(self) -> None:
        """Check time again before the first explicit approval."""
        revision = self.draft()
        with patch.dict(
            app.dependency_overrides,
            {planning_time: lambda: NOW + timedelta(minutes=1)},
        ):
            response = self.client.post(f"/api/scheduling/versions/{revision}/approve")
        self.assertEqual(response.status_code, 409)
        self.assertIn("already started", response.json()["detail"])

    def test_download_exports_the_exact_approved_snapshot(self) -> None:
        """Serve calendar bytes and headers after independent validation."""
        revision = self.draft()
        path = f"/api/scheduling/versions/{revision}"
        self.client.post(path + "/approve").raise_for_status()
        response = self.client.get(path + "/calendar.ics")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["content-type"].startswith("text/calendar"))
        self.assertEqual(
            response.headers["content-disposition"],
            'attachment; filename="deadline-rescue.ics"',
        )
        self.assertIn("no-store", response.headers["cache-control"])
        events = Calendar.from_ical(response.content).walk("VEVENT")
        plan = PlanStore(self.plan_path).get(self.client.cookies[COOKIE_NAME], revision)
        assert plan is not None
        self.assertEqual(
            [(event.decoded("DTSTART"), event.decoded("DTEND")) for event in events],
            [(s.start, s.end) for s in session_blocks(plan.sessions)],
        )
        self.assertNotIn(b"Private source passage", response.content)

    def test_download_rejects_a_draft_and_a_different_workspace(self) -> None:
        """A stored ID alone confers neither approval nor workspace access."""
        revision = self.draft()
        path = f"/api/scheduling/versions/{revision}"
        denied = self.client.get(path + "/calendar.ics")
        self.assertEqual(denied.status_code, 409)
        self.assertIn("Approve", denied.json()["detail"])
        self.client.post(path + "/approve").raise_for_status()
        with TestClient(app) as other:
            response = other.get(path + "/calendar.ics")
        self.assertEqual(response.status_code, 404)

    def test_new_draft_preserves_current_export_until_separately_approved(self) -> None:
        """Keep the latest approval eligible across later drafts."""
        due = "2026-11-25T11:00:00"
        first = self.draft(due)
        earlier = f"/api/scheduling/versions/{first}"
        self.client.post(earlier + "/approve").raise_for_status()
        with patch.dict(
            app.dependency_overrides,
            {planning_time: lambda: NOW + timedelta(minutes=1)},
        ):
            second = self.draft(due)
            later = f"/api/scheduling/versions/{second}"
            self.assertEqual(
                self.client.get(earlier + "/calendar.ics").status_code, 200
            )
            self.assertEqual(self.client.get(later + "/calendar.ics").status_code, 409)
            self.client.post(later + "/approve").raise_for_status()

        stale = self.client.get(earlier + "/calendar.ics")
        self.assertEqual(stale.status_code, 409)
        self.assertIn("latest approved version", stale.json()["detail"])
        self.assertEqual(self.client.get(later + "/calendar.ics").status_code, 200)

    def test_restore_ignores_drafts_and_other_workspaces(self) -> None:
        """Recover only the latest approval that belongs to the session."""
        first = self.draft()
        initial = self.client.get(LATEST_APPROVAL)
        self.assertEqual(initial.status_code, 200)
        self.assertEqual(initial.json(), {"plan": None})
        self.client.post(f"/api/scheduling/versions/{first}/approve").raise_for_status()
        self.assertNotEqual(self.draft(), first)
        self.assertEqual(
            self.client.get(LATEST_APPROVAL).json()["plan"]["version_id"], first
        )
        with TestClient(app) as other:
            response = other.get(LATEST_APPROVAL)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"plan": None})

    def test_restore_revalidates_saved_sessions(self) -> None:
        """Flag, rather than reject, an approved snapshot that fails validation."""
        revision = self.draft()
        self.client.post(
            f"/api/scheduling/versions/{revision}/approve"
        ).raise_for_status()
        with patch(
            "scheduling.api.validate_schedule",
            return_value=(Violation(ViolationCode.BUSY, ASSIGNMENT_ID),),
        ):
            response = self.client.get(LATEST_APPROVAL)
        self.assertEqual(response.status_code, 200)
        plan = response.json()["plan"]
        self.assertEqual(plan["version_id"], revision)
        self.assertFalse(plan["valid"])
        self.assertTrue(plan["inputs_changed"])
        self.assertIn("no longer fits", plan["invalid_reason"])
        healthy = self.client.get(LATEST_APPROVAL).json()["plan"]
        self.assertTrue(healthy["valid"])
        self.assertIsNone(healthy["invalid_reason"])

    def test_download_rejects_approved_version_after_workspace_edit(self) -> None:
        """A change to saved input blocks export of the stale approval."""
        revision = self.draft()
        path = f"/api/scheduling/versions/{revision}"
        self.client.post(path + "/approve").raise_for_status()
        changed = task(ASSIGNMENT_ID, "2026-11-25T10:30:00")
        changed["minutes"] = 30
        self.confirm(changed)
        response = self.client.get(path + "/calendar.ics")
        self.assertEqual(response.status_code, 409)
        self.assertIn("inputs changed", response.json()["detail"])

    def test_download_blocks_an_approved_snapshot_that_fails_validation(self) -> None:
        """Run the independent validator before serving any attachment."""
        revision = self.draft()
        path = f"/api/scheduling/versions/{revision}"
        self.client.post(path + "/approve").raise_for_status()
        with patch(
            "scheduling.export.validate_schedule",
            return_value=(Violation(ViolationCode.BUSY, ASSIGNMENT_ID),),
        ):
            response = self.client.get(path + "/calendar.ics")
        self.assertEqual(response.status_code, 409)
        self.assertIn("validation", response.json()["detail"])
        self.assertNotIn("content-disposition", response.headers)

    def test_preview_approval_export_and_replan_use_exact_versions(
        self,
    ) -> None:
        """Export, restore, and replan across separate approvals of each snapshot."""
        revision = self.draft("2026-11-25T11:30:00")
        path = f"/api/scheduling/versions/{revision}"
        self.client.post(path + "/approve").raise_for_status()
        store = PlanStore(self.plan_path)
        owner = self.client.cookies[COOKIE_NAME]
        previous = store.get(owner, revision)
        assert previous is not None
        events = self.exported_events(path, previous.sessions)
        with TestClient(app, cookies={COOKIE_NAME: owner}) as refreshed:
            response = refreshed.get(LATEST_APPROVAL)
        response.raise_for_status()
        self.assertEqual(response.headers["cache-control"], "private, no-store")
        snapshot = response.json()["plan"]
        self.assertEqual(
            (snapshot["version_id"], datetime.fromisoformat(snapshot["approved_at"])),
            (revision, NOW),
        )
        self.assertEqual(snapshot["titles"], {ASSIGNMENT_ID: "Lab report"})
        self.assertFalse(snapshot["inputs_changed"])
        self.assertNotIn("Private source passage", response.text)
        blocked = previous.sessions[0]
        self.import_busy_at(blocked)

        stale = self.client.get(LATEST_APPROVAL).json()["plan"]
        self.assertEqual(stale, {**snapshot, "inputs_changed": True})
        self.assertEqual(self.client.get(path + "/calendar.ics").status_code, 409)

        response = self.client.post(path + "/replan", json=PREVIEW)
        self.assertEqual(response.status_code, 200)
        current = response.json()
        self.assertEqual(current["result"]["status"], "optimal")
        self.assertNotEqual(current["version_id"], revision)
        self.assertEqual(current["changes"]["added"], [])
        self.assertEqual(current["changes"]["removed"], [])
        self.assertEqual(len(current["changes"]["moved"]), 1)
        move = current["changes"]["moved"][0]
        self.assertEqual(
            datetime.fromisoformat(move["previous"]["start"]), blocked.start
        )
        self.assertNotEqual(
            datetime.fromisoformat(move["current"]["start"]), blocked.start
        )
        stored = store.get(owner, current["version_id"])
        assert stored is not None
        self.assertIsNone(stored.approved_at)
        self.assertEqual(store.get(owner, revision), previous)
        new_path = f"/api/scheduling/versions/{current['version_id']}"
        self.assertEqual(self.client.get(new_path + "/calendar.ics").status_code, 409)
        self.client.post(new_path + "/approve").raise_for_status()
        revised_events = self.exported_events(new_path, stored.sessions)
        # 14:00-15:00 and 15:30-16:00 become one session from 14:30, so no
        # event keeps its UID (start changed or merged into a longer event).
        self.assertEqual(len(events), 2)
        self.assertEqual(len(revised_events), 1)
        self.assertTrue(
            {event["UID"] for event in events}.isdisjoint(
                {event["UID"] for event in revised_events}
            )
        )
        restored = self.client.get(LATEST_APPROVAL).json()["plan"]
        self.assertEqual(restored["version_id"], current["version_id"])
        self.assertFalse(restored["inputs_changed"])

    def test_replan_replay_pairs_the_move_with_its_explanation(self) -> None:
        """A conflict produces the same reason in the replay and explanation."""
        revision = self.draft("2026-11-25T11:30:00")
        owner = self.client.cookies[COOKIE_NAME]
        previous = PlanStore(self.plan_path).get(owner, revision)
        assert previous is not None
        self.import_busy_at(previous.sessions[0])

        response = self.client.post(
            f"/api/scheduling/versions/{revision}/replan", json=PREVIEW
        )
        response.raise_for_status()
        current = response.json()
        (move,) = current["changes"]["moved"]
        (replay,) = current["replay_moves"]
        self.assertEqual(replay["previous"], move["previous"])
        self.assertEqual(replay["current"], move["current"])
        self.assertEqual(
            replay["reason"], "Its old time now overlaps busy or blocked time."
        )
        self.assertIn("overlaps busy or blocked time", replay["explanation"])
        self.assertIn(replay["explanation"], current["explanation"].splitlines())

    def test_infeasible_replan_keeps_the_previous_approved_snapshot(self) -> None:
        """An unsuccessful search has no new draft or changes."""
        revision = self.draft()
        path = f"/api/scheduling/versions/{revision}"
        self.client.post(path + "/approve").raise_for_status()
        store = PlanStore(self.plan_path)
        owner = self.client.cookies[COOKIE_NAME]
        previous = store.get(owner, revision)
        self.import_busy()

        response = self.client.post(path + "/replan", json=PREVIEW)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["result"]["status"], "infeasible")
        self.assertIsNone(response.json()["changes"])
        self.assertIsNone(response.json()["version_id"])
        self.assertEqual(store.latest_approved(owner), previous)

    def test_empty_replan_can_replace_an_approved_version(self) -> None:
        """Approve a validated plan with no work remaining in its window."""
        revision = self.draft()
        old_path = f"/api/scheduling/versions/{revision}"
        self.client.post(old_path + "/approve").raise_for_status()
        self.confirm(task(ASSIGNMENT_ID, "2026-11-24T11:00:00"))

        response = self.client.post(old_path + "/replan", json=PREVIEW)
        response.raise_for_status()
        draft = response.json()
        self.assertEqual(draft["result"]["status"], "feasible")
        self.assertEqual(draft["result"]["sessions"], [])
        self.assertEqual(len(draft["changes"]["removed"]), 3)
        self.assertTrue(draft["version_id"])
        self.assertNotEqual(draft["version_id"], revision)

        path = f"/api/scheduling/versions/{draft['version_id']}"
        self.assertEqual(self.client.get(path + "/calendar.ics").status_code, 409)
        receipt = self.client.post(path + "/approve")
        receipt.raise_for_status()
        self.assertEqual(receipt.json()["version_id"], draft["version_id"])
        approved = PlanStore(self.plan_path).latest_approved(
            self.client.cookies[COOKIE_NAME]
        )
        assert approved is not None
        self.assertEqual(approved.version_id, draft["version_id"])
        self.assertEqual(approved.sessions, ())
        restored = self.client.get(LATEST_APPROVAL).json()["plan"]
        self.assertEqual(restored["version_id"], draft["version_id"])
        self.assertEqual(restored["sessions"], [])
        export = self.client.get(path + "/calendar.ics")
        self.assertEqual(export.status_code, 409)
        self.assertIn("no study sessions", export.json()["detail"])

    def test_other_workspace_cannot_read_a_replan_baseline(self) -> None:
        """The path's version must belong to the current workspace."""
        revision = self.draft()
        with TestClient(app) as other:
            response = other.post(
                f"/api/scheduling/versions/{revision}/replan", json=PREVIEW
            )
        self.assertEqual(response.status_code, 404)

    def test_progress_replanning_history_and_export(self) -> None:
        """Replan actual remaining minutes and retain each validated snapshot."""
        draft = self.draft("2026-11-26T12:00:00")
        versions = "/api/scheduling/versions/"
        self.client.post(versions + draft + "/approve").raise_for_status()
        work_url = f"/api/intake/tasks/{ASSIGNMENT_ID}/work"
        first = {"entry_id": str(uuid4()), "minutes": 35}
        for _ in range(2):
            self.client.post(work_url, json=first).raise_for_status()
        self.assertEqual(
            self.client.get(versions + draft + "/calendar.ics").status_code, 409
        )
        second = self.client.post(versions + draft + "/replan", json=PREVIEW).json()
        self.assertEqual(len(second["result"]["sessions"]), 2)
        current = versions + second["version_id"]
        self.client.post(current + "/approve").raise_for_status()
        self.assertEqual(
            self.client.get(current + "/calendar.ics").content.count(b"BEGIN:VEVENT"), 1
        )
        self.client.post(
            work_url, json={"entry_id": str(uuid4()), "minutes": 55}
        ).raise_for_status()
        last = self.client.post(current + "/replan", json=PREVIEW).json()
        self.assertEqual(last["result"]["sessions"], [])
        with TestClient(app, cookies=self.client.cookies) as restored:
            state = restored.get("/api/intake/workspace").json()
        self.assertEqual(state["tasks"][0]["minutes"], 0)
        self.assertEqual(
            [p["version"] for p in state["plans"]],
            [last["version_id"], second["version_id"], draft],
        )
        self.assertEqual([len(p["sessions"]) for p in state["plans"]], [0, 2, 3])
        with TestClient(app) as other:
            self.assertEqual(other.get("/api/intake/workspace").json()["plans"], [])

    def test_calendar_coverage_survives_empty_import(self) -> None:
        """An empty calendar expansion cannot certify a different fortnight."""
        self.confirm(task(ASSIGNMENT_ID, "2026-11-26T10:30:00"))
        self.import_busy(CALENDAR.replace(b"20261125", b"20261215"))
        shifted = dict(PREVIEW, start_date="2026-12-03")
        url = "/api/scheduling/preview"
        self.assertEqual(self.client.post(url, json=shifted).status_code, 409)
        self.client.post(
            "/api/intake/calendar",
            data={"start": shifted["start_date"], "timezone": ZONE},
            files={"file": ("classes.ics", CALENDAR)},
        ).raise_for_status()
        self.client.post(url, json=shifted).raise_for_status()

    def test_replan_preserves_recorded_work_and_hard_limits(self) -> None:
        """Include completed blocks in the new daily capacity calculation."""
        revision = self.draft()
        store = PlanStore(self.plan_path)
        owner = self.client.cookies[COOKIE_NAME]
        previous = store.get(owner, revision)
        assert previous is not None
        history = (Session("earlier-task", NOW - timedelta(minutes=30), NOW),)
        windows = (TimeInterval(NOW, NOW + timedelta(minutes=90)),)
        with_progress = store.create_draft(
            owner,
            replace(
                previous.request,
                study_windows=windows,
                daily_max_minutes=120,
                completed_sessions=history,
            ),
            previous.sessions,
            titles=dict(previous.titles),
            input_revision=previous.input_revision,
        )
        response = self.client.post(
            f"/api/scheduling/versions/{with_progress.version_id}/replan", json=PREVIEW
        )
        self.assertEqual(response.status_code, 200)
        item = store.get(owner, response.json()["version_id"])
        assert item is not None
        self.assertEqual(item.request.completed_sessions, history)
        self.assertEqual(item.request.daily_max_minutes, 120)
        self.assertEqual(item.request.study_windows, windows)
