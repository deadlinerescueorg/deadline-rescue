"""Tests for the intake evaluation runner in ``evaluation/intake/run.py``.

The full corpus takes tens of seconds to replay, so these tests exercise the
scoring rules on synthetic drafts and replay only a small subset end to end.
"""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import httpx2

from agent import llm
from agent.llm import prime_reasoning_catalog
from evaluation.intake import run
from intake import calendars, pdf
from intake.api import app, model_transport


def draft(course: str, title: str, due: str = "", page: int = 1) -> dict[str, Any]:
    """Build a parser draft with the fields the scorer reads."""
    return {
        "id": f"{course}-{title}",
        "course": course,
        "title": title,
        "due": due,
        "needs_date_review": not due,
        "page": page,
    }


def bundle(**overrides: object) -> run.Bundle:
    """Return a one-task text bundle, with optional overrides."""
    case: dict[str, Any] = {
        "bundle": 99,
        "split": "unit",
        "format": "text",
        "document": "COMS W4111\nLab 1 due Nov 26, 2026 at 5 PM",
        "tasks": [
            {
                "title": "Lab 1",
                "course": "COMS W4111",
                "due": "2026-11-26T17:00",
                "excerpt": "Lab 1 due Nov 26, 2026 at 5 PM",
            }
        ],
        "calendar": "weekly",
    }
    case.update(overrides)
    return cast("run.Bundle", case)


class ScoreTests(unittest.TestCase):
    """Pure scoring rules."""

    def test_spurious_candidates_lower_candidate_precision_only(self) -> None:
        """Undated distractors count against candidate precision, not dated."""
        drafts = [
            draft("COMS W4111", "Lab 1", "2026-11-26T17:00"),
            draft("COMS W4111", "Office hours"),
        ]
        counts, paired = run.score(bundle(), drafts)
        self.assertEqual((counts["tp"], counts["fp"], counts["fn"]), (1, 0, 0))
        self.assertEqual((counts["matched"], counts["spurious"]), (1, 1))
        self.assertEqual(paired, [drafts[0]])

    def test_false_flags_and_flag_recall(self) -> None:
        """A blank draft for a dated gold task is a false review flag."""
        tasks = [
            {"title": "Lab 1", "course": "C", "due": "2026-11-26T17:00", "excerpt": ""},
            {"title": "Essay", "course": "C", "due": "", "excerpt": ""},
        ]
        counts, _ = run.score(
            bundle(tasks=tasks), [draft("C", "Lab 1"), draft("C", "Essay")]
        )
        self.assertEqual(counts["false_flags"], 1)
        self.assertEqual((counts["flagged"], counts["missing"]), (1, 1))
        self.assertEqual(counts["fn"], 1)

    def test_each_draft_matches_at_most_one_gold_task(self) -> None:
        """Gold tasks sharing a key cannot all reuse one draft."""
        tasks = [
            {"title": "Quiz", "course": "C", "due": "", "excerpt": "", "page": 1},
            {"title": "Quiz", "course": "C", "due": "", "excerpt": "", "page": 2},
        ]
        counts, paired = run.score(
            bundle(format="pdf", tasks=tasks), [draft("C", "Quiz", page=2)]
        )
        self.assertEqual((counts["matched"], counts["flagged"]), (1, 1))
        self.assertEqual(counts["pages_checked"], 1)
        self.assertEqual(paired[1], None)

    def test_duplicate_keys_pair_by_deadline_first(self) -> None:
        """With two same-named tasks, each draft goes to the task it dates."""
        tasks = [
            {"title": "Quiz", "course": "C", "due": "2026-11-20T17:00", "excerpt": ""},
            {"title": "Quiz", "course": "C", "due": "2026-11-27T17:00", "excerpt": ""},
        ]
        drafts = [
            draft("C", "Quiz", "2026-11-27T17:00"),
            draft("C", "Quiz", "2026-11-20T17:00"),
        ]
        _, paired = run.score(bundle(tasks=tasks), drafts)
        self.assertEqual(paired, [drafts[1], drafts[0]])

    def test_pdf_page_attribution(self) -> None:
        """PDF bundles check each matched draft's page against the gold page."""
        tasks = [
            {"title": "Lab 1", "course": "C", "due": "", "excerpt": "", "page": 2},
            {"title": "Lab 2", "course": "C", "due": "", "excerpt": ""},
            {"title": "Lab 3", "course": "C", "due": "", "excerpt": ""},
        ]
        counts, _ = run.score(
            bundle(format="pdf", tasks=tasks),
            [draft("C", "Lab 1", page=2), draft("C", "Lab 2", page=3)],
        )
        self.assertEqual((counts["pages_correct"], counts["pages_checked"]), (1, 2))

    def test_summary_reports_n_with_every_rate(self) -> None:
        """Each percentage carries its numerator and denominator."""
        row: run.BundleResult = {
            "bundle": 1,
            "split": "unit",
            "tp": 1,
            "fp": 1,
            "fn": 0,
            "candidates": 3,
            "matched": 2,
            "spurious": 1,
            "gold": 2,
            "missing": 0,
            "flagged": 0,
            "false_flags": 0,
            "pages_checked": 0,
            "pages_correct": 0,
            "round_trip_tasks": True,
            "round_trip_calendar": False,
        }
        summary = run.summarize([row])["unit"]
        self.assertEqual(
            summary["dated_candidate_precision"],
            {"correct": 1, "n": 2, "percent": 50.0},
        )
        self.assertEqual(summary["candidate_precision"]["percent"], 66.7)
        self.assertIsNone(summary["review_flag_recall"]["percent"])
        self.assertEqual(summary["round_trip_calendar"]["correct"], 0)


class ReplayTests(unittest.TestCase):
    """End-to-end replay of a small subset through the HTTP routes."""

    def test_main_writes_output_for_selected_bundles(self) -> None:
        """``--output`` writes the scorecard; the shipped bundles round-trip."""
        cases = [c for c in run.load_bundles() if c["bundle"] in {1, 2}]
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(run, "load_bundles", return_value=cases),
        ):
            out = Path(directory) / "results.json"
            self.assertEqual(run.main(["--output", str(out)]), 0)
            report = json.loads(out.read_text())
        self.assertEqual([b["bundle"] for b in report["bundles"]], [1, 2])
        dev = report["summary"]["development"]
        want = {"correct": 2, "n": 2, "percent": 100.0}
        self.assertEqual(dev["deadline_recall"], want)
        self.assertTrue(all(b["round_trip_tasks"] for b in report["bundles"]))
        self.assertTrue(all(b["round_trip_calendar"] for b in report["bundles"]))

    def test_replay_ignores_the_sandbox_wall_clock_budget(self) -> None:
        """A starved host must not turn the parser's 10-15 s budget into a 422.

        The calendar and PDF readers run in child processes with a wall-clock
        budget. Under CPU load a child can miss it, which once failed the
        evaluation on ``/api/intake/calendar``. The replay checks parsing,
        not host speed, so it lifts the budget; here the budget is made
        impossibly small and the replay must still pass.
        """
        cases = [c for c in run.load_bundles() if c["bundle"] in {1, 2}]
        with (
            patch.object(calendars, "TIME_LIMIT_SECONDS", 0.0),
            patch.object(pdf, "TIME_LIMIT_SECONDS", 0.0),
        ):
            report = run.evaluate(cases)
        self.assertTrue(all(b["round_trip_calendar"] for b in report["bundles"]))
        self.assertTrue(all(b["round_trip_tasks"] for b in report["bundles"]))

    def test_main_prints_to_stdout(self) -> None:
        """Without ``--output`` the scorecard goes to standard output."""
        cases = [c for c in run.load_bundles() if c["bundle"] == 1]
        stdout = io.StringIO()
        with (
            patch.object(run, "load_bundles", return_value=cases),
            redirect_stdout(stdout),
        ):
            self.assertEqual(run.main(["--split", "development"]), 0)
        self.assertEqual(json.loads(stdout.getvalue())["bundles"][0]["tp"], 1)

    def test_unknown_split_is_an_error(self) -> None:
        """Filtering to an unknown split exits with status 2."""
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            self.assertEqual(run.main(["--split", "nope"]), 2)
        self.assertIn("nope", stderr.getvalue())

    def test_help(self) -> None:
        """``--help`` documents the options."""
        stdout = io.StringIO()
        with redirect_stdout(stdout), self.assertRaises(SystemExit) as exit_info:
            run.main(["--help"])
        self.assertEqual(exit_info.exception.code, 0)
        self.assertIn("--output", stdout.getvalue())


class ModelRunTests(unittest.TestCase):
    """``--extractor llm`` reads through the BYOK headers with a mock provider."""

    SENTINEL = "SENTINEL-eval-replies-must-never-be-recorded"

    def run_llm(self, answer: str, *extra: str) -> tuple[int, str, str]:
        """Run bundle 1 with a provider that always replies ``answer``."""
        cases = [c for c in run.load_bundles() if c["bundle"] == 1]
        requests: list[httpx2.Request] = []

        def handle(request: httpx2.Request) -> httpx2.Response:
            requests.append(request)
            body = {"choices": [{"message": {"content": answer}}]}
            return httpx2.Response(200, json=body)

        self.requests = requests
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch.object(run, "load_bundles", return_value=cases),
            patch.dict(
                app.dependency_overrides,
                {model_transport: lambda: httpx2.MockTransport(handle)},
            ),
            patch.dict(os.environ, {"EVAL_TEST_KEY": self.SENTINEL}),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            code = run.main(
                [
                    "--extractor",
                    "llm",
                    "--provider",
                    "openrouter",
                    "--api-key-env",
                    "EVAL_TEST_KEY",
                    "--model",
                    "vendor/model:free",
                    "--pause",
                    "0",
                    *extra,
                ]
            )
        return code, stdout.getvalue(), stderr.getvalue()

    def test_a_model_run_records_how_drafts_were_read(self) -> None:
        """Bundle 1 read by the model; the key never appears in the report."""
        case = next(c for c in run.load_bundles() if c["bundle"] == 1)
        gold = case["tasks"][0]
        line = next(ln for ln in case["document"].splitlines() if gold["title"] in ln)
        answer = json.dumps(
            {
                "items": [
                    {
                        "title": gold["title"],
                        "course": gold["course"],
                        "due_text": line,
                        "source_quote": line,
                    },
                    {"title": "Invented", "due_text": "", "source_quote": "not there"},
                ]
            }
        )
        code, out, _ = self.run_llm(answer)
        self.assertEqual(code, 0)
        self.assertNotIn(self.SENTINEL, out)
        report = json.loads(out)
        bundle = report["bundles"][0]
        self.assertEqual(bundle["reader"], "assistant")
        self.assertEqual(bundle["model_requests"], 1)
        self.assertEqual(bundle["dropped_ungrounded"], 1)
        self.assertEqual(report["extractor"]["model"], "vendor/model:free")
        self.assertEqual(report["extractor"]["prompt_sha256"], run.prompt_hash())
        summary = report["summary"]["development"]
        self.assertEqual(summary["model_requests"], 1)
        self.assertEqual(summary["fallbacks"], 0)
        self.assertEqual(len(self.requests), 1)

    def test_a_fallback_is_counted(self) -> None:
        """Invalid output is scored as the built-in reader's drafts."""
        code, out, _ = self.run_llm("no json here")
        self.assertEqual(code, 0)
        summary = json.loads(out)["summary"]["development"]
        self.assertEqual(summary["fallbacks"], 1)
        self.assertEqual(summary["deadline_recall"]["percent"], 100.0)

    def test_saved_replies_replay_offline(self) -> None:
        """``--replay`` re-scores saved replies with no key and no network."""
        case = next(c for c in run.load_bundles() if c["bundle"] == 1)
        gold = case["tasks"][0]
        line = next(ln for ln in case["document"].splitlines() if gold["title"] in ln)
        content = json.dumps(
            {
                "items": [
                    {
                        "title": gold["title"],
                        "course": gold["course"],
                        "due_text": line,
                        "source_quote": line,
                    }
                ]
            }
        )
        saved = {
            "extractor": {
                "extractor": "llm",
                "provider": "openrouter",
                "model": "vendor/model:free",
                "prompt_sha256": run.prompt_hash(),
                "max_output_tokens": 1,
                "run_date": "2026-12-04",
            },
            "replies": {
                "1": [
                    {
                        "status": 200,
                        "body": {"choices": [{"message": {"content": content}}]},
                    }
                ]
            },
        }
        stdout = io.StringIO()
        # Cold model catalog: the replay itself must keep the chat client from
        # fetching it, and nothing may reach the saved replies but the parse.
        prime_reasoning_catalog(None)
        self.addCleanup(prime_reasoning_catalog, None)
        sent: list[str] = []
        real_send = llm.send_within_deadline

        def record(
            request: httpx2.Request,
            *,
            limits: llm.RequestLimits,
            transport: httpx2.BaseTransport | None = None,
        ) -> httpx2.Response:
            """Note each request's method and pass it on (the model one is mocked)."""
            sent.append(request.method)
            return real_send(request, limits=limits, transport=transport)

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(run, "send_within_deadline") as network,
            patch("agent.llm.send_within_deadline", side_effect=record),
            redirect_stdout(stdout),
        ):
            path = Path(directory) / "replies.json"
            path.write_text(json.dumps(saved))
            code = run.main(["--replay", str(path), "--bundle", "1", "--pause", "0"])
        self.assertEqual(code, 0)
        network.assert_not_called()
        self.assertEqual(sent, ["POST"])
        report = json.loads(stdout.getvalue())
        self.assertEqual(report["bundles"][0]["reader"], "assistant")
        self.assertEqual(report["bundles"][0]["tp"], 1)
        self.assertEqual(report["extractor"]["model"], "vendor/model:free")

    def test_a_replay_serves_exactly_the_recorded_attempts(self) -> None:
        """A recorded timeout replays as a timeout, with no extra attempt."""
        cases = [c for c in run.load_bundles() if c["bundle"] == 1]
        log = run.ReplyLog({"1": [{"status": 0, "body": None}]})
        headers = {"X-Model-Provider": "openrouter", "X-Model-Key": "R" * 20}
        headers["X-Model-Name"] = "vendor/model:free"
        extractor = run.Extractor(headers, retry_wait=0.0, attempts={1: 1})
        report = run.evaluate(cases, extractor, log)
        bundle = report["bundles"][0]
        self.assertEqual(bundle.get("fallback"), "timeout")
        self.assertEqual(bundle.get("model_requests"), 1)

    def test_a_recorded_connection_failure_replays_as_one(self) -> None:
        """A connection error is saved as an attempt and replays as unavailable."""
        log = run.ReplyLog()
        log.bundle = 3
        request = httpx2.Request("POST", "https://example.invalid")
        with (
            patch.object(
                run, "send_within_deadline", side_effect=httpx2.ConnectError("x")
            ),
            self.assertRaises(httpx2.ConnectError),
        ):
            log.handle(request)
        self.assertEqual(log.replies["3"], [{"status": run.UNREACHABLE, "body": None}])
        replay = run.ReplyLog(log.replies)
        replay.bundle = 3
        with self.assertRaises(httpx2.ConnectError):
            replay.handle(request)

    def test_a_replay_scores_only_recorded_bundles(self) -> None:
        """Unrecorded bundles are left out, or refused when asked for."""
        saved = {
            "extractor": {
                "extractor": "llm",
                "provider": "openrouter",
                "model": "vendor/model:free",
                "prompt_sha256": run.prompt_hash(),
                "max_output_tokens": 1,
                "run_date": "2026-12-04",
            },
            "replies": {"1": [{"status": 429, "body": {"error": {}}}]},
        }
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            tempfile.TemporaryDirectory() as directory,
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            path = Path(directory) / "replies.json"
            path.write_text(json.dumps(saved))
            self.assertEqual(run.main(["--replay", str(path)]), 0)
            self.assertEqual(run.main(["--replay", str(path), "--bundle", "2"]), 2)
        self.assertEqual(
            [b["bundle"] for b in json.loads(stdout.getvalue())["bundles"]], [1]
        )
        self.assertIn("No recorded replies for bundle(s) 2", stderr.getvalue())

    def test_recorded_replies_drop_reasoning_and_redact_the_key(self) -> None:
        """A provider body that repeats the key is saved redacted."""
        body = {
            "user_id": "user_account_identifier",
            "choices": [
                {
                    "message": {
                        "content": f"echo {self.SENTINEL}",
                        "reasoning": "long thoughts",
                        "reasoning_details": [{"text": "more"}],
                    }
                }
            ],
        }
        log = run.ReplyLog()
        log.bundle = 7
        request = httpx2.Request(
            "POST",
            "https://example.invalid",
            headers={"Authorization": f"Bearer {self.SENTINEL}"},
        )
        with patch.object(
            run, "send_within_deadline", return_value=httpx2.Response(200, json=body)
        ):
            answer = log.handle(request)
        self.assertEqual(answer.status_code, 200)
        saved = json.dumps(log.replies)
        self.assertNotIn(self.SENTINEL, saved)
        self.assertNotIn("long thoughts", saved)
        self.assertNotIn("user_account_identifier", saved)
        self.assertEqual(
            log.replies["7"][0]["body"]["choices"][0]["message"]["content"],
            "echo [redacted]",
        )

    def test_a_missing_key_stops_the_run_with_a_fixed_message(self) -> None:
        """Without the variable the run stops before any request."""
        stderr = io.StringIO()
        argv = ["--extractor", "llm", "--api-key-env", "ABSENT_KEY", "--model", "m/x"]
        with patch.dict(os.environ, {}, clear=True), redirect_stderr(stderr):
            code = run.main(argv)
        self.assertEqual(code, 2)
        self.assertIn("No API key", stderr.getvalue())

    def test_a_rules_run_has_no_model_fields(self) -> None:
        """The default report shape is unchanged (CI compares it)."""
        cases = [c for c in run.load_bundles() if c["bundle"] == 1]
        stdout = io.StringIO()
        with (
            patch.object(run, "load_bundles", return_value=cases),
            redirect_stdout(stdout),
        ):
            run.main([])
        report = json.loads(stdout.getvalue())
        self.assertNotIn("extractor", report)
        self.assertNotIn("reader", report["bundles"][0])
        self.assertNotIn("model_requests", report["summary"]["development"])


if __name__ == "__main__":
    unittest.main()
