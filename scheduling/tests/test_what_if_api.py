"""HTTP tests for the "what if" preview: solve a proposed change, save nothing."""

import os
import sqlite3
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch
from zoneinfo import ZoneInfo

import httpx2
from fastapi import HTTPException
from fastapi.testclient import TestClient

from intake.tests.inline_sandbox import use_inline_sandbox
from scheduling import api
from scheduling.api import app, planning_time
from scheduling.replan import ReplanResult, replan_schedule
from scheduling.solver import SolveResult, SolveStatus

ZONE = "America/New_York"
# Wednesday 9:00 AM in New York.
NOW = datetime(2026, 11, 25, 14, tzinfo=UTC)
WINDOW = {"start_date": "2026-11-25", "timezone": ZONE}
WHAT_IF = "/api/scheduling/what-if"
APPLY_WHAT_IF = WHAT_IF + "/apply-limits"
LAB = "fd24e7ba-1d9c-4c55-bfa9-c8042ee23a01"
ESSAY = "43c1c4f4-5bd4-44a0-abfa-795e77d78002"
QUIZ = "8a3f2c1e-6b7d-4e5f-9a0b-1c2d3e4f5a6b"
WEEK = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def assignment(
    task_id: str, title: str, due: str, minutes: int, **changes: object
) -> dict[str, Any]:
    """Build one intake task payload (``due`` is a local time)."""
    return {
        "id": task_id,
        "title": title,
        "course": "CHEM 101",
        "due": due,
        "minutes": minutes,
        "priority": "normal",
        "source": "assignment.pdf",
        "page": 1,
        "excerpt": "Private source passage",
        **changes,
    }


def dump(path: Path) -> list[str]:
    """Return every statement of one SQLite file (schema and rows), or none."""
    if not path.exists():
        return []
    with sqlite3.connect(path) as db:
        return list(db.iterdump())


def blocks(sessions: list[dict[str, Any]]) -> set[tuple[str, str]]:
    """Reduce JSON sessions to comparable (task, start) pairs."""
    return {(s["task_id"], s["start"]) for s in sessions}


def local_days(sessions: list[dict[str, Any]]) -> set[str]:
    """Name the local weekdays the sessions start on."""
    zone = ZoneInfo(ZONE)
    return {
        datetime.fromisoformat(s["start"]).astimezone(zone).strftime("%A").lower()
        for s in sessions
    }


class WhatIfTestCase(unittest.TestCase):
    """A workspace with two assignments and an approved plan."""

    def setUp(self) -> None:
        """Isolate the databases, freeze the clock, and approve a first plan."""
        use_inline_sandbox(self)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.workspace_db = Path(folder.name) / "workspace.sqlite3"
        self.plan_db = Path(folder.name) / "plans.sqlite3"
        environment = patch.dict(
            os.environ,
            DEADLINE_DB=str(self.workspace_db),
            DEADLINE_PLAN_DB=str(self.plan_db),
        )
        environment.start()
        self.addCleanup(environment.stop)
        clock = patch.dict(app.dependency_overrides, {planning_time: lambda: NOW})
        clock.start()
        self.addCleanup(clock.stop)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.confirm(
            [
                assignment(LAB, "Lab 4", "2026-11-27T17:00:00", 120),
                assignment(ESSAY, "Essay", "2026-11-30T17:00:00", 180),
            ]
        ).raise_for_status()
        self.baseline = self.approve()

    def confirm(
        self, tasks: list[dict[str, Any]], client: TestClient | None = None
    ) -> httpx2.Response:
        """Save tasks for real through intake."""
        return (client or self.client).post(
            "/api/intake/confirm", json={"timezone": ZONE, "tasks": tasks}
        )

    def approve(self) -> dict[str, Any]:
        """Draft, approve and return the current plan."""
        draft = self.client.post("/api/scheduling/preview", json=WINDOW)
        draft.raise_for_status()
        version = draft.json()["version_id"]
        self.client.post(
            f"/api/scheduling/versions/{version}/approve"
        ).raise_for_status()
        approved = self.client.get("/api/scheduling/versions/latest-approved")
        approved.raise_for_status()
        plan: dict[str, Any] = approved.json()["plan"]
        return plan

    def what_if(self, **change: object) -> httpx2.Response:
        """Ask for a preview of one change in the usual window."""
        return self.client.post(WHAT_IF, json={**WINDOW, **change})

    def snapshot(self) -> tuple[list[str], list[str]]:
        """Every statement of both databases."""
        return dump(self.workspace_db), dump(self.plan_db)

    def saved(self, task_id: str) -> dict[str, Any]:
        """Read one saved task as the student's page sees it."""
        tasks = self.client.get("/api/intake/workspace").json()["tasks"]
        row: dict[str, Any] = next(t for t in tasks if t["id"] == task_id)
        return row


class WhatIfSideEffectTests(WhatIfTestCase):
    """The preview never writes."""

    def test_every_kind_of_change_leaves_both_databases_untouched(self) -> None:
        """No task, limit, plan version, revision, pace row or document is written."""
        lab = self.saved(LAB)
        changes: dict[str, dict[str, Any]] = {
            "tasks": {"tasks": [assignment(QUIZ, "Quiz", "2026-11-26T17:00:00", 90)]},
            "estimate": {
                "edits": [{"id": LAB, "minutes": 240, "revision": lab["revision"]}]
            },
            "deadline": {"edits": [{"id": LAB, "due": "2026-11-26T12:00:00"}]},
            "limits": {"limits": {"daily_max_minutes": 60}},
            "rest": {"rest": {"days_off": ["thursday"]}},
        }
        before = self.snapshot()
        for name, change in changes.items():
            with self.subTest(change=name):
                response = self.what_if(**change)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(self.snapshot(), before)

    def test_a_refused_change_writes_nothing_either(self) -> None:
        """A change the save would refuse also leaves everything as it was."""
        before = self.snapshot()
        response = self.what_if(
            tasks=[assignment(QUIZ, "Quiz", "2026-11-01T01:30:00", 90)]
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.snapshot(), before)

    def test_a_preview_does_not_use_up_the_next_real_revision(self) -> None:
        """The real save after a preview gets the revision it would have had."""
        newest = max(self.saved(LAB)["revision"], self.saved(ESSAY)["revision"])
        self.what_if(tasks=[assignment(QUIZ, "Quiz", "2026-11-26T17:00:00", 90)])
        self.confirm(
            [assignment(QUIZ, "Quiz", "2026-11-26T17:00:00", 90)]
        ).raise_for_status()
        self.assertEqual(self.saved(QUIZ)["revision"], newest + 1)

    def test_the_approved_plan_and_tasks_are_unchanged_after_a_preview(self) -> None:
        """The saved plan is still the approved one, and still current."""
        self.what_if(tasks=[assignment(QUIZ, "Quiz", "2026-11-26T17:00:00", 90)])
        latest = self.client.get("/api/scheduling/versions/latest-approved")
        plan = latest.json()["plan"]
        self.assertEqual(plan["version_id"], self.baseline["version_id"])
        self.assertFalse(plan["inputs_changed"])
        workspace = self.client.get("/api/intake/workspace").json()
        self.assertEqual(
            sorted(t["title"] for t in workspace["tasks"]), ["Essay", "Lab 4"]
        )


class WhatIfPlanTests(WhatIfTestCase):
    """The would-be plan, its diff and its status."""

    def test_compares_the_selected_draft_instead_of_the_approved_plan(self) -> None:
        """Return the exact future baseline used for calculating the changes."""
        self.client.put(
            "/api/scheduling/constraints", json={"daily_max_minutes": 120}
        ).raise_for_status()
        draft = self.client.post("/api/scheduling/preview", json=WINDOW).json()
        self.assertNotEqual(
            blocks(draft["result"]["sessions"]), blocks(self.baseline["sessions"])
        )
        before = self.snapshot()
        response = self.what_if(
            baseline_version_id=draft["version_id"], limits={"daily_max_minutes": 60}
        )
        response.raise_for_status()
        result = response.json()
        self.assertEqual(result["baseline_sessions"], draft["result"]["sessions"])
        expected = blocks(result["baseline_sessions"])
        changes = result["changes"]
        expected -= blocks(changes["removed"])
        expected -= blocks([move["previous"] for move in changes["moved"]])
        expected |= blocks(changes["added"])
        expected |= blocks([move["current"] for move in changes["moved"]])
        self.assertEqual(blocks(result["sessions"]), expected)
        self.assertEqual(self.snapshot(), before)

    def test_comparison_cannot_read_another_workspaces_plan(self) -> None:
        """The optional baseline must belong to the calling workspace."""
        with TestClient(app) as another:
            response = another.post(
                WHAT_IF,
                json={
                    **WINDOW,
                    "baseline_version_id": self.baseline["version_id"],
                    "limits": {"daily_max_minutes": 240},
                },
            )
            self.assertEqual(response.status_code, 404)

    def test_keep_saves_the_exact_preview_as_a_new_draft(self) -> None:
        """Save settings and exact validated sessions while preserving approval."""
        limits = {"daily_max_minutes": 90, "revision": 0}
        preview = self.what_if(limits=limits).json()
        self.assertIn(preview["status"], ("fits", "triage"))
        payload = {
            **WINDOW,
            "limits": limits,
            "baseline_version_id": self.baseline["version_id"],
            "preview_revision": preview.get("preview_revision"),
            "status": preview["status"],
            "sessions": preview["sessions"],
        }
        kept = self.client.post(APPLY_WHAT_IF, json=payload)
        kept.raise_for_status()
        draft = kept.json()
        self.assertEqual(draft["result"]["sessions"], preview["sessions"])
        self.assertEqual(draft["changes"], preview["changes"])
        self.assertNotEqual(draft["version_id"], self.baseline["version_id"])
        current = self.client.get("/api/scheduling/versions/latest-approved").json()
        self.assertEqual(current["plan"]["version_id"], self.baseline["version_id"])
        effective = self.client.get("/api/scheduling/constraints").json()
        self.assertEqual(effective["daily_max_minutes"], 90)
        self.assertEqual(effective["revision"], 1)
        after = self.snapshot()
        self.assertEqual(self.client.post(APPLY_WHAT_IF, json=payload).status_code, 409)
        self.assertEqual(self.snapshot(), after)

    def test_keep_rejects_expired_sessions_and_changed_assignments(self) -> None:
        """A stale preview changes neither the limits nor the saved plan."""
        limits = {"daily_max_minutes": 90, "revision": 0}
        preview = self.what_if(limits=limits).json()
        payload = {
            **WINDOW,
            "limits": limits,
            "preview_revision": preview.get("preview_revision"),
            "status": preview["status"],
            "sessions": preview["sessions"],
        }
        start = datetime.fromisoformat(preview["sessions"][0]["start"])
        before = self.snapshot()
        with patch.dict(
            app.dependency_overrides,
            {planning_time: lambda: start + timedelta(minutes=1)},
        ):
            self.assertEqual(
                self.client.post(APPLY_WHAT_IF, json=payload).status_code, 409
            )
        self.assertEqual(self.snapshot(), before)

        self.confirm([assignment(ESSAY, "Essay", "2026-11-30T17:00:00", 210)])
        before = self.snapshot()
        self.assertEqual(self.client.post(APPLY_WHAT_IF, json=payload).status_code, 409)
        self.assertEqual(self.snapshot(), before)

    def test_a_new_task_that_fits_adds_sessions_and_says_so_calmly(self) -> None:
        """The summary names what was added and ends with the good news."""
        body = self.what_if(
            tasks=[assignment(QUIZ, "Quiz", "2026-11-26T17:00:00", 90)]
        ).json()
        self.assertEqual(body["status"], "fits")
        self.assertTrue(body["has_baseline"])
        self.assertEqual(body["shortfalls"], [])
        self.assertIn(QUIZ, {s["task_id"] for s in body["sessions"]})
        added = body["changes"]["added"]
        self.assertEqual({s["task_id"] for s in added}, {QUIZ})
        self.assertTrue(body["summary"].startswith("This would add 1 session on "))
        self.assertTrue(body["summary"].endswith("Everything is still on time."))

    def test_the_diff_turns_the_approved_plan_into_the_would_be_plan(self) -> None:
        """Baseline, minus removed, with moves and additions applied, is the plan."""
        # The approved plan fills 9-11 AM today with Lab 4; a quiz due at 11 AM
        # needs that time, so Lab 4 has to move.
        body = self.what_if(
            tasks=[assignment(QUIZ, "Quiz", "2026-11-25T11:00:00", 60)]
        ).json()
        changes = body["changes"]
        expected = blocks(self.baseline["sessions"])
        expected -= blocks(changes["removed"])
        expected -= blocks([m["previous"] for m in changes["moved"]])
        expected |= blocks([m["current"] for m in changes["moved"]])
        expected |= blocks(changes["added"])
        self.assertEqual(blocks(body["sessions"]), expected)
        self.assertTrue(changes["moved"])
        self.assertIn("move Lab 4 from ", body["summary"])
        self.assertIn("add 1 session", body["summary"])

    def test_the_would_be_plan_is_what_saving_then_replanning_gives(self) -> None:
        """Preview and the real path agree on the sessions."""
        task = assignment(QUIZ, "Quiz", "2026-11-26T17:00:00", 90)
        body = self.what_if(tasks=[task]).json()
        self.confirm([task]).raise_for_status()
        replan = self.client.post(
            f"/api/scheduling/versions/{self.baseline['version_id']}/replan",
            json=WINDOW,
        )
        replan.raise_for_status()
        self.assertEqual(
            blocks(replan.json()["result"]["sessions"]), blocks(body["sessions"])
        )

    def test_a_change_that_does_not_matter_changes_nothing(self) -> None:
        """A later deadline for work already planned early moves nothing."""
        body = self.what_if(edits=[{"id": ESSAY, "due": "2026-12-01T17:00:00"}]).json()
        self.assertEqual(body["status"], "fits")
        self.assertEqual(body["changes"], {"moved": [], "added": [], "removed": []})
        self.assertTrue(body["summary"].startswith("This would not change your plan."))

    def test_work_due_before_the_window_is_named_not_called_on_time(self) -> None:
        """Moving a deadline before the window leaves it out, and the page says so."""
        body = self.what_if(edits=[{"id": LAB, "due": "2026-11-24T17:00:00"}]).json()
        self.assertEqual(body["excluded_task_ids"], [LAB])
        self.assertIn(
            "Lab 4 is due before your planning window starts, so it is not in "
            "this plan.",
            body["summary"],
        )
        self.assertIn("Everything in this plan", body["summary"])
        self.assertNotIn(LAB, {s["task_id"] for s in body["sessions"]})

    def test_a_pace_sized_batch_of_edits_is_accepted(self) -> None:
        """Overdue work is not limited to 30 tasks, so neither are edits."""
        ids = [f"00000000-0000-4000-8000-{n:012d}" for n in range(31)]
        for chunk in (ids[:30], ids[30:]):
            self.confirm(
                [
                    assignment(i, f"Old {i[-3:]}", "2026-11-01T17:00:00", 60)
                    for i in chunk
                ]
            ).raise_for_status()
        revisions = {i: self.saved(i)["revision"] for i in ids}
        response = self.what_if(
            edits=[{"id": i, "minutes": 90, "revision": revisions[i]} for i in ids]
        )
        self.assertEqual(response.status_code, 200, response.text)

    def test_work_that_cannot_fit_is_triage_with_honest_shortfalls(self) -> None:
        """Something would have to give, and the page says exactly what."""
        body = self.what_if(
            tasks=[
                assignment(
                    QUIZ, "Thesis", "2026-11-26T17:00:00", 40 * 60, priority="high"
                )
            ]
        ).json()
        self.assertEqual(body["status"], "triage")
        self.assertTrue(body["shortfalls"])
        for item in body["shortfalls"]:
            self.assertGreater(item["remaining_minutes"], item["planned_minutes"])
        self.assertIn("Something would have to give: ", body["summary"])
        self.assertNotIn("Everything is still on time", body["summary"])
        self.assertTrue(body["explanation"])

    def test_a_smaller_daily_limit_is_previewed_without_saving_it(self) -> None:
        """A limits change is solved as it would be saved, and the old limit stays."""
        body = self.what_if(limits={"daily_max_minutes": 30}).json()
        self.assertEqual(body["status"], "triage")
        saved = self.client.get("/api/scheduling/constraints").json()
        self.assertIsNone(saved["daily_max_minutes"])
        self.assertEqual(saved["revision"], 0)

    def test_a_day_off_keeps_sessions_off_that_day(self) -> None:
        """Rest rules are previewed like limits."""
        body = self.what_if(rest={"days_off": ["thursday", "friday"]}).json()
        self.assertFalse(local_days(body["sessions"]) & {"thursday", "friday"})
        self.assertIn(body["status"], {"fits", "triage"})

    def test_without_an_approved_plan_there_is_nothing_to_compare(self) -> None:
        """A new workspace gets the would-be plan and no diff."""
        with TestClient(app) as fresh:
            self.confirm(
                [assignment(LAB, "Lab 4", "2026-11-27T17:00:00", 120)], fresh
            ).raise_for_status()
            body = fresh.post(
                WHAT_IF, json={**WINDOW, "limits": {"daily_max_minutes": 480}}
            ).json()
        self.assertFalse(body["has_baseline"])
        self.assertIsNone(body["changes"])
        self.assertTrue(body["sessions"])
        self.assertTrue(body["summary"].startswith("You don't have an approved plan"))

    @staticmethod
    def solved(status: SolveStatus) -> ReplanResult:
        """A canned solver outcome with no plan."""
        return ReplanResult(SolveResult(status, status.value), ())

    def test_infeasible_is_reported_when_the_best_plan_cannot_be_worked_out(
        self,
    ) -> None:
        """Proof it cannot fit, without a plan, is said plainly."""
        outcomes = [
            self.solved(SolveStatus.INFEASIBLE),
            self.solved(SolveStatus.UNRESOLVED),
        ]
        with patch.object(api, "replan_schedule", side_effect=outcomes):
            body = self.what_if(
                tasks=[assignment(QUIZ, "Quiz", "2026-11-26T17:00:00", 90)]
            ).json()
        self.assertEqual(body["status"], "infeasible")
        self.assertIsNone(body["changes"])
        self.assertIn("would not all fit", body["summary"])
        self.assertIn("Nothing has been changed", body["summary"])

    def test_a_solver_that_cannot_tell_is_not_called_infeasible(self) -> None:
        """A timeout is reported as unresolved, never as a proof."""
        with patch.object(
            api, "replan_schedule", return_value=self.solved(SolveStatus.UNRESOLVED)
        ):
            body = self.what_if(
                tasks=[assignment(QUIZ, "Quiz", "2026-11-26T17:00:00", 90)]
            ).json()
        self.assertEqual(body["status"], "unresolved")
        self.assertIn("so I can't say", body["summary"])

    def test_the_best_plan_is_only_solved_when_the_work_does_not_fit(self) -> None:
        """A plan that fits costs one solve; only infeasible work costs a second."""
        with patch.object(api, "replan_schedule", wraps=replan_schedule) as run:
            self.what_if(tasks=[assignment(QUIZ, "Quiz", "2026-11-26T17:00:00", 90)])
            self.assertEqual(run.call_count, 1)
            run.reset_mock()
            self.what_if(
                tasks=[assignment(QUIZ, "Thesis", "2026-11-26T17:00:00", 40 * 60)]
            )
            self.assertEqual(run.call_count, 2)
            self.assertFalse(run.call_args_list[0].kwargs.get("triage"))
            self.assertTrue(run.call_args_list[1].kwargs["triage"])


class WhatIfValidationTests(WhatIfTestCase):
    """The same rules as the real save, ownership included."""

    def test_exactly_one_change_is_required(self) -> None:
        """None, or two at once, is a 422."""
        self.assertEqual(self.what_if().status_code, 422)
        both = self.what_if(
            limits={"daily_max_minutes": 60}, rest={"days_off": ["sunday"]}
        )
        self.assertEqual(both.status_code, 422)

    def test_an_edit_needs_a_new_estimate_or_deadline(self) -> None:
        """An empty edit is refused."""
        self.assertEqual(self.what_if(edits=[{"id": LAB}]).status_code, 422)

    def test_deadlines_follow_the_saves_rules(self) -> None:
        """Date-only, ambiguous-clock and unknown-zone deadlines are 422."""
        for due in ("2026-11-27", "2026-11-01T01:30:00"):
            with self.subTest(due=due):
                response = self.what_if(tasks=[assignment(QUIZ, "Quiz", due, 90)])
                self.assertEqual(response.status_code, 422)
        bad_zone = self.client.post(
            WHAT_IF,
            json={
                "start_date": "2026-11-25",
                "timezone": "Not/AZone",
                "tasks": [assignment(QUIZ, "Quiz", "2026-11-26T17:00:00", 90)],
            },
        )
        self.assertEqual(bad_zone.status_code, 422)

    def test_invalid_limits_and_rest_are_refused_like_the_save(self) -> None:
        """A limit the save would reject is rejected here."""
        self.assertEqual(
            self.what_if(limits={"daily_max_minutes": -5}).status_code, 422
        )
        self.assertEqual(self.what_if(rest={"days_off": WEEK}).status_code, 422)

    def test_an_estimate_below_logged_work_is_refused(self) -> None:
        """The save's own rule: you cannot estimate less than you already did."""
        self.client.post(
            f"/api/intake/tasks/{LAB}/work",
            json={"entry_id": "0b4f9d5e-1c2a-4d6e-8f7a-3b5c7d9e1f20", "minutes": 60},
        ).raise_for_status()
        response = self.what_if(edits=[{"id": LAB, "minutes": 30}])
        self.assertEqual(response.status_code, 409)
        self.assertIn("below the work already completed", response.text)

    def test_the_workspace_task_limit_applies(self) -> None:
        """Thirty new assignments on top of one saved is over the limit.

        The limit counts work not yet due by the real clock, so these are
        due far in the future.
        """
        self.confirm(
            [assignment(QUIZ, "Quiz", "2099-01-05T17:00:00", 30)]
        ).raise_for_status()
        many = [
            assignment(
                f"00000000-0000-4000-8000-{n:012d}",
                f"Task {n}",
                "2099-01-20T17:00:00",
                30,
            )
            for n in range(30)
        ]
        before = self.snapshot()
        response = self.what_if(tasks=many)
        self.assertEqual(response.status_code, 422)
        self.assertIn("up to 30 unfinished", response.text)
        self.assertEqual(self.snapshot(), before)

    def test_another_workspaces_task_is_not_found_or_stale(self) -> None:
        """A task id from someone else's workspace cannot be edited or probed."""
        with TestClient(app) as other:
            edit = other.post(
                WHAT_IF, json={**WINDOW, "edits": [{"id": LAB, "minutes": 60}]}
            )
            self.assertEqual(edit.status_code, 404)
            claimed = other.post(
                WHAT_IF,
                json={
                    **WINDOW,
                    "tasks": [
                        assignment(
                            LAB, "Mine now", "2026-11-27T17:00:00", 60, revision=1
                        )
                    ],
                },
            )
            self.assertEqual(claimed.status_code, 409)

    def test_another_workspaces_approved_plan_is_never_the_baseline(self) -> None:
        """A different student's preview does not see this student's plan."""
        with TestClient(app) as other:
            body = other.post(
                WHAT_IF,
                json={
                    **WINDOW,
                    "tasks": [assignment(QUIZ, "Quiz", "2026-11-26T17:00:00", 90)],
                },
            ).json()
        self.assertFalse(body["has_baseline"])
        self.assertEqual({s["task_id"] for s in body["sessions"]}, {QUIZ})


class WhatIfStaleTests(WhatIfTestCase):
    """Revisions: a preview of an old read is refused, and so is saving it."""

    def test_an_old_task_revision_is_a_409_in_the_preview_and_the_save(self) -> None:
        """Preview, then someone else edits: the save still gets the calm 409."""
        seen = self.saved(LAB)
        edit = {"edits": [{"id": LAB, "minutes": 240, "revision": seen["revision"]}]}
        self.assertEqual(self.what_if(**edit).status_code, 200)
        self.client.patch(
            f"/api/intake/tasks/{LAB}", json={"priority": "high"}
        ).raise_for_status()
        self.assertEqual(self.what_if(**edit).status_code, 409)
        stale_save = self.confirm(
            [
                assignment(
                    LAB, "Lab 4", "2026-11-27T17:00:00", 240, revision=seen["revision"]
                )
            ]
        )
        self.assertEqual(stale_save.status_code, 409)
        self.assertIn("changed since you looked", stale_save.text)
        self.assertEqual(self.saved(LAB)["estimated_minutes"], 120)

    def test_old_limits_and_rest_revisions_are_409(self) -> None:
        """Another tab saved limits since: previews and saves both say 409."""
        self.client.put(
            "/api/scheduling/constraints", json={"daily_max_minutes": 240}
        ).raise_for_status()
        limits = self.what_if(limits={"daily_max_minutes": 60, "revision": 0})
        self.assertEqual(limits.status_code, 409)
        rest = self.what_if(rest={"days_off": ["sunday"], "revision": 0})
        self.assertEqual(rest.status_code, 409)
        save = self.client.put(
            "/api/scheduling/constraints",
            json={"daily_max_minutes": 60, "revision": 0},
        )
        self.assertEqual(save.status_code, 409)
        current = self.what_if(limits={"daily_max_minutes": 60, "revision": 1})
        self.assertEqual(current.status_code, 200)

    def test_limits_without_rest_keep_the_saved_rest_like_the_save(self) -> None:
        """Previewing limits does not silently drop the saved rest rules."""
        self.client.put(
            "/api/scheduling/constraints/rest", json={"days_off": ["thursday"]}
        ).raise_for_status()
        body = self.what_if(limits={"daily_max_minutes": 480}).json()
        self.assertNotIn("thursday", local_days(body["sessions"]))


class WhatIfCostTests(WhatIfTestCase):
    """The preview is bounded: one at a time per workspace, a few overall."""

    def test_a_busy_server_asks_the_student_to_wait(self) -> None:
        """No slot free is a 429 with Retry-After, and nothing is solved."""
        with (
            patch.object(api, "WHAT_IF_MAX_ACTIVE", 0),
            patch.object(api, "replan_schedule") as run,
        ):
            response = self.what_if(limits={"daily_max_minutes": 60})
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers["Retry-After"], "3")
        run.assert_not_called()

    def test_a_workspace_holds_one_slot(self) -> None:
        """A second preview of one workspace waits; others do not."""
        with api._what_if_slot("a"):
            with self.assertRaises(HTTPException) as busy, api._what_if_slot("a"):
                pass
            self.assertEqual(busy.exception.status_code, 429)
            with api._what_if_slot("b"):
                pass

    def test_the_slot_is_released_when_the_solve_fails(self) -> None:
        """An error inside the slot still frees it, and so does a normal exit."""
        with self.assertRaises(RuntimeError), api._what_if_slot("a"):
            raise RuntimeError("solver failed")
        self.assertNotIn("a", api._WHAT_IF_ACTIVE)
        with api._what_if_slot("a"):
            self.assertIn("a", api._WHAT_IF_ACTIVE)
        self.assertNotIn("a", api._WHAT_IF_ACTIVE)

    def test_a_failed_request_frees_the_slot_for_the_next_one(self) -> None:
        """A solver crash returns an error, and the next preview still runs."""
        with (
            patch.object(api, "replan_schedule", side_effect=RuntimeError("boom")),
            TestClient(app, raise_server_exceptions=False) as client,
        ):
            client.cookies.update(self.client.cookies)
            crashed = client.post(
                WHAT_IF, json={**WINDOW, "limits": {"daily_max_minutes": 60}}
            )
        self.assertEqual(crashed.status_code, 500)
        self.assertEqual(
            self.what_if(limits={"daily_max_minutes": 60}).status_code, 200
        )

    def test_the_solver_keeps_its_usual_time_budget(self) -> None:
        """No extra time is granted for a preview."""
        with patch.object(api, "replan_schedule", wraps=replan_schedule) as run:
            self.what_if(limits={"daily_max_minutes": 60})
        for call in run.call_args_list:
            self.assertNotIn("time_limit_seconds", call.kwargs)


if __name__ == "__main__":
    unittest.main()
