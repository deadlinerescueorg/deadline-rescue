"""Replay the annotated bundles through the shipped intake HTTP endpoints.

Run from the repository root::

    python -m evaluation.intake.run --output results.json
    python -m evaluation.intake.run --split stress

Every bundle in ``bundles.json`` is parsed by the real ``/parse/text`` or
``/parse/pdf`` route, scored against hand-written gold labels **before** any
correction, then replayed as a reviewed confirmation plus a calendar import and
read back through ``/workspace`` with a fresh client.

Per-bundle counts (see :class:`BundleResult`):

* ``tp``/``fp``/``fn`` compare pre-filled ``(course, title, due)`` tuples.
  ``tp / (tp + fp)`` is the *dated-candidate precision* reported since the
  first evaluation; it ignores undated candidates.
* ``candidates``/``matched``/``spurious`` count every draft. A draft matches a
  gold assignment when its course and title are equal (each gold assignment
  can be matched once). ``matched / candidates`` is the *candidate precision*,
  which also penalizes spurious undated drafts such as office hours.
* ``missing``/``flagged`` count gold assignments that need review and how many
  of those were left blank with a review flag; ``false_flags`` counts matched
  drafts flagged for review although the gold label has an explicit deadline.
* ``round_trip_tasks``/``round_trip_calendar`` are persistence round-trip
  checks: the reviewed gold records and the calendar oracle must be read back
  unchanged. They do not measure extraction.

``--extractor llm`` sends the bring-your-own-key headers with every parse
request, so the same routes read each document with a real model through
:mod:`intake.assisted` (grounded extraction). The key is read from the
environment variable named by ``--api-key-env`` (default: the provider's) and
is never written to the report. Model runs add per-bundle and per-split
``model_requests``, ``fallbacks`` (bundles the built-in reader handled after a
model failure), ``dropped_ungrounded`` and ``dropped_invalid`` counts and an
``extractor`` block naming the provider, model and a hash of the frozen prompt.
The default ``--extractor rules`` output is unchanged, so CI can keep
comparing it with ``results.json``.

``--record FILE`` saves every provider reply of a model run (status and JSON
body, reasoning fields removed and the key redacted) next to the extractor
block. ``--replay FILE`` re-scores those saved replies offline through the
same routes, with no network and no key, so a committed run can be checked
by anyone and code changes to grounding can be re-scored without new
requests (prompt changes cannot; the replies belong to the recorded prompt).
"""

import argparse
import hashlib
import json
import os
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, NotRequired, TypedDict, cast
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx2
from fastapi.testclient import TestClient

from agent.byok import KEY_HEADER, MODEL_HEADER, PROVIDER_HEADER
from agent.llm import (
    REASONING_FIELDS,
    RequestLimits,
    offline_reasoning_catalog,
    redact,
    send_within_deadline,
)
from agent.providers import (
    UnknownProviderError,
    add_provider_arguments,
    api_key_for,
    provider_named,
    selected_provider,
)
from evaluation.intake.weights_eval import WeightsReport, evaluate_weights
from intake import calendars, pdf
from intake.api import app, model_transport
from intake.assisted import (
    EXTRACTION_MAX_TOKENS,
    SYSTEM_PROMPT,
    Fallback,
    extraction_timeout,
)

ROOT = Path(__file__).resolve().parent
BASE = "/api/intake"
# The parse routes refuse writes without the app's own CSRF header.
CSRF = {"X-Requested-With": "deadline-rescue"}
ZONE = "America/New_York"
NO_COURSE = "Unspecified"
WINDOW_START = "2026-11-22"
# The calendar and PDF readers run in child processes with a 10-15 s wall-clock
# budget that includes process start-up. On a loaded host a child can miss it
# and the route answers 422, which made this evaluation flaky. The replay
# scores parsing, not host speed, so it lifts that budget (the sandbox's own
# limits are tested in ``intake/tests/test_sandbox.py``).
SANDBOX_BUDGET_SECONDS = 600.0
# Hand-annotated UTC start/end pairs for the Nov 22-Dec 6 local window.
FIRST = ("2026-11-24T15:00", "2026-11-24T16:00")
BUSY: dict[str, list[tuple[str, str]]] = {
    "weekly": [FIRST, ("2026-12-01T15:00", "2026-12-01T16:00")],
    "transparent": [],
    "all-day": [("2026-11-26T05:00", "2026-11-27T05:00")],
    "overlap": [("2026-11-24T15:00", "2026-11-24T17:30")],
    "floating": [("2026-11-28T14:30", "2026-11-28T16:00")],
    "exception": [FIRST],
    # Stress-split fixtures (not shared with the development/held-out splits).
    # Weekly Pacific-time seminar 10:00-11:30 PST with one occurrence moved
    # by a RECURRENCE-ID override from Dec 1 to Dec 2 13:00-14:30 PST.
    "override": [
        ("2026-11-24T18:00", "2026-11-24T19:30"),
        ("2026-12-02T21:00", "2026-12-02T22:30"),
    ],
    # A floating daily 07:00-08:00 shift (COUNT=3) plus a cancelled event and a
    # DURATION-based Saturday event straddling the window end.
    "mixed": [
        ("2026-11-23T12:00", "2026-11-23T13:00"),
        ("2026-11-24T12:00", "2026-11-24T13:00"),
        ("2026-11-25T12:00", "2026-11-25T13:00"),
        ("2026-12-06T04:00", "2026-12-06T05:00"),
    ],
}


# Model fallbacks worth one more try after a pause (``--retries``); the
# others (a refused key, invalid output) would fail the same way again.
TRANSIENT = frozenset(
    {Fallback.TIMEOUT, Fallback.RATE_LIMITED, Fallback.UNAVAILABLE, Fallback.MALFORMED}
)
RETRY_WAIT_SECONDS = 20.0
# Recorded statuses for attempts that got no HTTP reply.
TIMED_OUT = 0
UNREACHABLE = -1
# Provider fields that identify the evaluator's account in error bodies.
ACCOUNT_FIELDS = frozenset({"user_id"})
REDACTED_ID = "[redacted]"
# Stands in for the key when saved replies are replayed; it reaches no network.
REPLAY_KEY = "REPLAY-PLACEHOLDER-reaches-no-network"
BEARER = "Bearer "


# Gold-label annotations that describe the source text but are not part of the
# saved assignment record (see GoldTask).
ANNOTATIONS = ("stated", "zone", "review_reason", "title_note")


class GoldTask(TypedDict):
    """A hand-labelled assignment; ``due`` is ``""`` when review is required."""

    title: str
    course: str
    due: str
    excerpt: str
    page: NotRequired[int]
    # Annotations for the ``real_dev`` and ``real_heldout`` splits. They record
    # what the text says independently of the due-date policy and are never
    # scored or confirmed.
    stated: NotRequired[str]
    zone: NotRequired[str]
    review_reason: NotRequired[str]
    title_note: NotRequired[str]


class Bundle(TypedDict):
    """One annotated document paired with a calendar fixture."""

    bundle: int
    split: str
    format: Literal["text", "pdf"]
    document: str
    tasks: list[GoldTask]
    calendar: str
    file: NotRequired[str]
    source: NotRequired[dict[str, str]]
    notes: NotRequired[str]


class BundleResult(TypedDict):
    """Scores for one bundle (see the module docstring for definitions)."""

    bundle: int
    split: str
    tp: int
    fp: int
    fn: int
    candidates: int
    matched: int
    spurious: int
    gold: int
    missing: int
    flagged: int
    false_flags: int
    pages_checked: int
    pages_correct: int
    round_trip_tasks: bool
    round_trip_calendar: bool
    # Present only for ``--extractor llm`` runs.
    reader: NotRequired[str]
    fallback: NotRequired[str | None]
    model_requests: NotRequired[int]
    dropped_ungrounded: NotRequired[int]
    dropped_invalid: NotRequired[int]


class Rate(TypedDict):
    """A ratio reported together with its numerator and denominator."""

    correct: int
    n: int
    percent: float | None


class SplitSummary(TypedDict):
    """Aggregated scores for one split."""

    bundles: int
    deadline_recall: Rate
    dated_candidate_precision: Rate
    candidate_precision: Rate
    assignment_recall: Rate
    review_flag_recall: Rate
    false_review_flags: int
    spurious_candidates: int
    page_attribution: Rate
    round_trip_tasks: Rate
    round_trip_calendar: Rate
    # Present only for ``--extractor llm`` runs.
    model_requests: NotRequired[int]
    fallbacks: NotRequired[int]
    dropped_ungrounded: NotRequired[int]
    dropped_invalid: NotRequired[int]


class ExtractorInfo(TypedDict):
    """What produced a model run's drafts; never includes the key."""

    extractor: str
    provider: str
    model: str
    prompt_sha256: str
    max_output_tokens: int
    run_date: str


class Report(TypedDict):
    """The machine-readable scorecard written by :func:`main`."""

    summary: dict[str, SplitSummary]
    bundles: list[BundleResult]
    extractor: NotRequired[ExtractorInfo]
    # Grade-weight extraction and matching on weights.json (rules runs only).
    weights: NotRequired[WeightsReport]


@dataclass(frozen=True)
class Extractor:
    """How the parse routes are asked to read: rules (no headers) or a model.

    ``headers`` carry the BYOK provider, model and key; they are excluded from
    ``repr`` so the key cannot reach a log or traceback. ``pause`` seconds
    pass before each model parse, and a transient fallback is retried up to
    ``retries`` times after ``retry_wait`` seconds.
    """

    headers: Mapping[str, str] = field(default_factory=dict, repr=False)
    pause: float = 0.0
    retries: int = 0
    retry_wait: float = RETRY_WAIT_SECONDS
    # Replays only: how many attempts each bundle recorded.
    attempts: Mapping[int, int] = field(default_factory=dict)

    @property
    def assisted(self) -> bool:
        """Report whether a model reads the documents."""
        return bool(self.headers)


RULES = Extractor()


class ReplyLog:
    """Record each provider reply per bundle, or replay recorded ones.

    Installed as the intake app's model transport. ``bundle`` is set by the
    runner before each parse. Recording sends the request on the real network
    within the extraction deadline, and keeps the status and JSON body with
    reasoning fields removed and the key redacted. Replaying answers from the
    saved list, in order; a bundle with no saved reply gets a 503.
    """

    def __init__(self, saved: Mapping[str, list[dict[str, Any]]] | None = None) -> None:
        """Start recording, or replay ``saved`` replies keyed by bundle number."""
        self.bundle = 0
        self.replaying = saved is not None
        self.saved = {k: list(v) for k, v in (saved or {}).items()}
        self.replies: dict[str, list[dict[str, Any]]] = {}

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        """Answer one provider request (see the class docstring)."""
        key = str(self.bundle)
        if self.replaying:
            queue = self.saved.get(key, [])
            if not queue:
                return httpx2.Response(503, json={"error": {}})
            saved = queue.pop(0)
            if saved["status"] == TIMED_OUT:
                raise httpx2.ReadTimeout("Recorded timeout.")
            if saved["status"] == UNREACHABLE:
                raise httpx2.ConnectError("Recorded connection failure.")
            return httpx2.Response(saved["status"], json=saved["body"])
        seconds = extraction_timeout()
        try:
            answer = send_within_deadline(
                request, limits=RequestLimits(seconds, seconds)
            )
        except httpx2.TimeoutException:
            self.replies.setdefault(key, []).append({"status": TIMED_OUT, "body": None})
            raise
        except httpx2.RequestError:
            self.replies.setdefault(key, []).append(
                {"status": UNREACHABLE, "body": None}
            )
            raise
        try:
            body = answer.json()
        except ValueError:
            body = None
        secret = request.headers.get("Authorization", "").removeprefix(BEARER)
        kept = json.loads(redact(json.dumps(scrub(body)), secret))
        self.replies.setdefault(key, []).append(
            {"status": answer.status_code, "body": kept}
        )
        headers = {
            name: answer.headers[name]
            for name in ("retry-after",)
            if name in answer.headers
        }
        return httpx2.Response(answer.status_code, headers=headers, json=body)


def scrub(body: object) -> object:
    """Return a copy of a provider body fit to commit.

    Reasoning fields are dropped (they are long and never scored), and every
    account identifier (``user_id``, which OpenRouter puts in 429 bodies) is
    replaced, so a record does not identify the evaluator's account.
    """
    if isinstance(body, list):
        return [scrub(value) for value in body]
    if not isinstance(body, dict):
        return body
    return {
        name: REDACTED_ID if name in ACCOUNT_FIELDS else scrub(value)
        for name, value in body.items()
        if name not in REASONING_FIELDS
    }


Key = tuple[str, str]


def load_bundles(path: Path = ROOT / "bundles.json") -> list[Bundle]:
    """Read the annotated manifest."""
    return cast("list[Bundle]", json.loads(path.read_text()))


def pdf_name(case: Bundle) -> str:
    """Return the PDF fixture file name for a PDF bundle."""
    return case.get("file", f"bundle-{case['bundle']:02}.pdf")


def _deadlines(rows: Iterable[dict[str, Any]]) -> Counter[tuple[str, str, str]]:
    """Count pre-filled ``(course, title, due)`` tuples."""
    return Counter((r["course"], r["title"], r["due"]) for r in rows if r["due"])


def _keys(rows: Iterable[dict[str, Any]]) -> Counter[Key]:
    """Count ``(course, title)`` keys."""
    return Counter((r["course"], r["title"]) for r in rows)


def pair(
    tasks: Sequence[GoldTask], drafts: Sequence[dict[str, Any]]
) -> list[dict[str, Any] | None]:
    """Match each gold task to at most one draft with the same key.

    Each draft is used once. Among same-key drafts, one with the task's
    deadline is preferred, then the earliest unused one.

    Returns:
        For each gold task, in order, its draft or ``None``.
    """
    unused: dict[Key, list[dict[str, Any]]] = {}
    for draft in drafts:
        unused.setdefault((draft["course"], draft["title"]), []).append(draft)
    paired: list[dict[str, Any] | None] = [None] * len(tasks)
    # Exact deadline matches first, so a later dated draft is not taken early.
    for exact in (True, False):
        for index, task in enumerate(tasks):
            pool = unused.get((task["course"], task["title"]), [])
            if paired[index] is not None or not pool:
                continue
            found = next((d for d in pool if d["due"] == task["due"]), None)
            if found is None and not exact:
                found = pool[0]
            if found is not None:
                pool.remove(found)
                paired[index] = found
    return paired


def score(
    case: Bundle, drafts: Sequence[dict[str, Any]]
) -> tuple[dict[str, int], list[dict[str, Any] | None]]:
    """Score raw drafts against the gold labels before any correction.

    Returns:
        The extraction counts and, for each gold task in order, its matching
        draft (see :func:`pair`) or ``None``.
    """
    gold = [dict(t) for t in case["tasks"]]
    predicted, expected = _deadlines(drafts), _deadlines(gold)
    hits = sum((predicted & expected).values())
    matched = sum((_keys(drafts) & _keys(gold)).values())
    paired = pair(case["tasks"], drafts)
    flagged = false_flags = pages_checked = pages_correct = 0
    for task, found in zip(case["tasks"], paired, strict=True):
        if found is None:
            continue
        review = bool(found["needs_date_review"]) and not found["due"]
        if task["due"]:
            false_flags += review
        else:
            flagged += review
        if case["format"] == "pdf":
            pages_checked += 1
            pages_correct += found["page"] == task.get("page", 1)
    counts = {
        "tp": hits,
        "fp": sum(predicted.values()) - hits,
        "fn": sum(expected.values()) - hits,
        "candidates": len(drafts),
        "matched": matched,
        "spurious": len(drafts) - matched,
        "gold": len(gold),
        "missing": sum(not t["due"] for t in case["tasks"]),
        "flagged": flagged,
        "false_flags": false_flags,
        "pages_checked": pages_checked,
        "pages_correct": pages_correct,
    }
    return counts, paired


def parse_drafts(
    case: Bundle, client: TestClient, extractor: Extractor
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Parse the bundle's document through its route, with any model headers.

    Returns:
        The drafts and, for model runs, how they were read (see
        :class:`BundleResult`); the second item is empty for rule runs.
    """
    requests = 0
    tries = extractor.retries + 1
    if extractor.attempts:
        tries = extractor.attempts.get(case["bundle"], 1)
    for attempt in range(tries):
        if extractor.assisted:
            time.sleep(extractor.pause if attempt == 0 else extractor.retry_wait)
        if case["format"] == "pdf":
            source = pdf_name(case)
            response = client.post(
                BASE + "/parse/pdf",
                files={"file": (source, (ROOT / source).read_bytes())},
                headers=CSRF | dict(extractor.headers),
            )
        else:
            response = client.post(
                BASE + "/parse/text",
                json={"text": case["document"]},
                headers=CSRF | dict(extractor.headers),
            )
        response.raise_for_status()
        requests += int(response.headers.get("X-Intake-Model-Requests", "0"))
        fallback = response.headers.get("X-Intake-Fallback")
        if fallback not in TRANSIENT:
            break
    rows = cast("list[dict[str, Any]]", response.json())
    if not extractor.assisted:
        return rows, {}
    return rows, {
        "reader": response.headers.get("X-Intake-Reader", ""),
        "fallback": fallback,
        "model_requests": requests,
        "dropped_ungrounded": int(response.headers.get("X-Intake-Dropped", "0")),
        "dropped_invalid": int(response.headers.get("X-Intake-Dropped-Invalid", "0")),
    }


def replay(
    case: Bundle, client: TestClient, extractor: Extractor = RULES
) -> BundleResult:
    """Score raw predictions first, then replay human-reviewed gold records."""

    def call(
        path: str,
        payload: object = None,
        files: dict[str, tuple[str, bytes]] | None = None,
        data: dict[str, str] | None = None,
    ) -> object:
        result = client.post(BASE + path, json=payload, files=files, data=data)
        result.raise_for_status()
        return cast("object", result.json())

    source = pdf_name(case) if case["format"] == "pdf" else "Pasted instructions"
    rows, reading = parse_drafts(case, client, extractor)
    counts, candidates = score(case, rows)

    reviewed = [
        dict(
            {k: v for k, v in task.items() if k not in ANNOTATIONS},
            id=found["id"] if found else str(uuid4()),
            # The confirm route requires a course; the real splits have gold
            # tasks whose source names none (scored with course "").
            course=task["course"] or NO_COURSE,
            due=task["due"] or "2026-12-02T17:00",
            priority="normal",
            minutes=90,
            source=source,
            page=task.get("page", 1),
        )
        for task, found in zip(case["tasks"], candidates, strict=True)
    ]
    if reviewed:  # precision-check bundles have no gold tasks to confirm
        call("/confirm", {"timezone": ZONE, "tasks": reviewed})
    calendar = case["calendar"]
    fname = calendar + ".ics"
    call(
        "/calendar",
        data={"start": WINDOW_START, "timezone": ZONE},
        files={"file": (fname, (ROOT / fname).read_bytes())},
    )
    # New client reads the persisted workspace using the same cookie.
    state = cast(
        "dict[str, list[dict[str, Any]]]",
        TestClient(app, cookies=client.cookies).get(BASE + "/workspace").json(),
    )
    saved = {t["id"]: t for t in state["tasks"]}

    def persisted(task: dict[str, Any]) -> bool:
        local = datetime.fromisoformat(task["due"]).replace(tzinfo=ZoneInfo(ZONE))
        want = dict(
            task,
            due=local.astimezone(UTC).isoformat(),
            timezone=ZONE,
            estimated_minutes=90,
            completed_minutes=0,
            # A confirmation without a kind saves ordinary work.
            kind=task.get("kind", "assignment"),
            # Revisions are unique per write; only their presence is checked.
            revision=saved.get(task["id"], {}).get("revision"),
            document=task.get("document"),
            prerequisites=[],
            parent=None,
            stage=None,
        )
        return saved.get(task["id"]) == want

    spans = [(b["start"], b["end"]) for b in state["busy"]]
    oracle = [(a + ":00+00:00", b + ":00+00:00") for a, b in BUSY[calendar]]
    result: BundleResult = {
        "bundle": case["bundle"],
        "split": case["split"],
        "tp": counts["tp"],
        "fp": counts["fp"],
        "fn": counts["fn"],
        "candidates": counts["candidates"],
        "matched": counts["matched"],
        "spurious": counts["spurious"],
        "gold": counts["gold"],
        "missing": counts["missing"],
        "flagged": counts["flagged"],
        "false_flags": counts["false_flags"],
        "pages_checked": counts["pages_checked"],
        "pages_correct": counts["pages_correct"],
        "round_trip_tasks": len(saved) == len(reviewed)
        and all(map(persisted, reviewed)),
        "round_trip_calendar": spans == oracle
        and all(b["source"] == fname for b in state["busy"]),
    }
    result.update(cast("BundleResult", reading))
    return result


def rate(correct: int, n: int) -> Rate:
    """Return ``correct / n`` as a percentage rounded to one decimal place."""
    return {
        "correct": correct,
        "n": n,
        "percent": round(100 * correct / n, 1) if n else None,
    }


def summarize(results: Sequence[BundleResult]) -> dict[str, SplitSummary]:
    """Aggregate per-bundle results by split, preserving first-seen order."""
    summary: dict[str, SplitSummary] = {}
    for split in dict.fromkeys(r["split"] for r in results):
        rows = [r for r in results if r["split"] == split]

        def total(field: str, rows: list[BundleResult] = rows) -> int:
            return sum(int(cast("dict[str, Any]", r)[field]) for r in rows)

        tp, fp, fn = total("tp"), total("fp"), total("fn")
        summary[split] = {
            "bundles": len(rows),
            "deadline_recall": rate(tp, tp + fn),
            "dated_candidate_precision": rate(tp, tp + fp),
            "candidate_precision": rate(total("matched"), total("candidates")),
            "assignment_recall": rate(total("matched"), total("gold")),
            "review_flag_recall": rate(total("flagged"), total("missing")),
            "false_review_flags": total("false_flags"),
            "spurious_candidates": total("spurious"),
            "page_attribution": rate(total("pages_correct"), total("pages_checked")),
            "round_trip_tasks": rate(total("round_trip_tasks"), len(rows)),
            "round_trip_calendar": rate(total("round_trip_calendar"), len(rows)),
        }
        if all("reader" in r for r in rows):
            summary[split].update(
                {
                    "model_requests": total("model_requests"),
                    "fallbacks": sum(bool(r.get("fallback")) for r in rows),
                    "dropped_ungrounded": total("dropped_ungrounded"),
                    "dropped_invalid": total("dropped_invalid"),
                }
            )
    return summary


def evaluate(
    cases: Sequence[Bundle], extractor: Extractor = RULES, log: ReplyLog | None = None
) -> Report:
    """Replay ``cases`` against a throwaway database and summarize them.

    With ``log``, model requests go through it (recording or replaying).
    """
    overrides = (
        {}
        if log is None
        else {model_transport: lambda: httpx2.MockTransport(log.handle)}
    )
    results = []
    with (
        # A replay is offline: skip the OpenRouter model-catalog lookup. The
        # saved replies answer whatever request is sent, so the reasoning field
        # it would add or drop changes nothing. Restored on exit.
        offline_reasoning_catalog()
        if log is not None and log.replaying
        else nullcontext(),
        tempfile.TemporaryDirectory() as directory,
        patch.dict("os.environ", DEADLINE_DB=str(Path(directory) / "eval.db")),
        patch.dict(app.dependency_overrides, overrides),
        patch.object(calendars, "TIME_LIMIT_SECONDS", SANDBOX_BUDGET_SECONDS),
        patch.object(pdf, "TIME_LIMIT_SECONDS", SANDBOX_BUDGET_SECONDS),
    ):
        for case in cases:
            if log is not None:
                log.bundle = case["bundle"]
            results.append(replay(case, TestClient(app), extractor))
    return {"summary": summarize(results), "bundles": results}


def prompt_hash() -> str:
    """Return the SHA-256 of the extraction system prompt, to pin a frozen run."""
    return hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest()


class SetupError(ValueError):
    """A model run cannot start. Messages are fixed text and never hold a key."""


MISSING_KEY = (
    "No API key: the variable named by --api-key-env (default: the provider's, "
    "for example OPENROUTER_API_KEY) is unset or empty."
)


def model_settings(
    args: argparse.Namespace, environ: Mapping[str, str]
) -> ExtractorInfo:
    """Resolve the provider and model of a model run; no key is read here.

    Raises:
        SetupError: An unknown provider or no model.
    """
    try:
        provider = selected_provider(environ, args.provider)
    except UnknownProviderError as error:
        raise SetupError(str(error)) from None
    model = (
        args.model
        or environ.get("DEADLINE_AGENT_MODEL", "").strip()
        or provider.default_model
    )
    if not model:
        raise SetupError(f"No {provider.label} model was requested; pass --model.")
    return {
        "extractor": "llm",
        "provider": provider.name,
        "model": model,
        "prompt_sha256": prompt_hash(),
        "max_output_tokens": EXTRACTION_MAX_TOKENS,
        "run_date": datetime.now(UTC).date().isoformat(),
    }


def model_headers(
    info: ExtractorInfo, environ: Mapping[str, str], variable: str | None
) -> dict[str, str]:
    """Return the BYOK request headers, reading the key from ``variable``.

    The key goes only into these headers, which :class:`Extractor` keeps out of
    its ``repr``; it is never part of the report or a message.

    Raises:
        SetupError: The variable is unset or empty (the fixed :data:`MISSING_KEY`).
    """
    provider = provider_named(info["provider"])
    secret = api_key_for(provider, environ, variable)
    if not secret:
        raise SetupError(MISSING_KEY)
    return {
        PROVIDER_HEADER: provider.name,
        MODEL_HEADER: info["model"],
        KEY_HEADER: secret,
    }


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    """Parse the command line."""
    parser = argparse.ArgumentParser(
        prog="python -m evaluation.intake.run",
        description="Replay the annotated intake bundles through the HTTP API "
        "and print a JSON scorecard.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="write the JSON scorecard to this file instead of standard output",
    )
    parser.add_argument(
        "--split",
        action="append",
        help="only evaluate this split (repeatable), e.g. development, "
        "held-out or stress",
    )
    parser.add_argument(
        "--bundle",
        type=int,
        action="append",
        help="only evaluate this bundle number (repeatable)",
    )
    parser.add_argument(
        "--extractor",
        choices=("rules", "llm"),
        default="rules",
        help="rules: the built-in reader (default, offline); llm: grounded "
        "extraction with a real model on --provider's key",
    )
    parser.add_argument(
        "--model", help="model ID for --extractor llm (default: $DEADLINE_AGENT_MODEL)"
    )
    add_provider_arguments(parser)
    parser.add_argument(
        "--pause",
        type=float,
        default=3.0,
        help="seconds to wait before each model request (default 3)",
    )
    recording = parser.add_mutually_exclusive_group()
    recording.add_argument(
        "--record",
        type=Path,
        metavar="FILE",
        help="with --extractor llm, save every provider reply to FILE",
    )
    recording.add_argument(
        "--replay",
        type=Path,
        metavar="FILE",
        help="re-score the replies saved by --record, offline and without a key",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=0,
        help="retries per bundle after a timeout, 429 or outage (default 0)",
    )
    return parser.parse_args(argv)


@dataclass
class Plan:
    """What one invocation scores and how; ``info`` and ``log`` are for model runs."""

    cases: list[Bundle]
    extractor: Extractor = RULES
    info: ExtractorInfo | None = None
    log: ReplyLog | None = None


def select(args: argparse.Namespace) -> list[Bundle]:
    """Return the bundles chosen by ``--split`` and ``--bundle``.

    Raises:
        SetupError: The selection is empty.
    """
    cases = load_bundles()
    if args.split:
        cases = [c for c in cases if c["split"] in args.split]
        if not cases:
            raise SetupError(f"No bundles in split(s): {', '.join(args.split)}")
    if args.bundle:
        cases = [c for c in cases if c["bundle"] in args.bundle]
        if not cases:
            raise SetupError("No such bundle.")
    return cases


def replay_plan(args: argparse.Namespace, cases: list[Bundle]) -> Plan:
    """Set up an offline re-scoring of the replies saved in ``args.replay``.

    Only recorded bundles are scored; an explicit selection that includes an
    unrecorded bundle is refused.

    Raises:
        SetupError: A selected bundle has no recorded replies.
    """
    recorded = json.loads(args.replay.read_text())
    replies = recorded["replies"]
    missing = [c["bundle"] for c in cases if str(c["bundle"]) not in replies]
    if missing and (args.split or args.bundle):
        listed = ", ".join(map(str, missing))
        raise SetupError(f"No recorded replies for bundle(s) {listed}.")
    info = cast("ExtractorInfo", recorded["extractor"])
    if info["prompt_sha256"] != prompt_hash():
        print(
            "Warning: the saved replies were made with another prompt.", file=sys.stderr
        )
    headers = {
        PROVIDER_HEADER: info["provider"],
        MODEL_HEADER: info["model"],
        KEY_HEADER: REPLAY_KEY,
    }
    # Replays exactly the recorded attempts of each bundle, without waiting.
    attempts = {int(k): len(v) for k, v in replies.items()}
    return Plan(
        [c for c in cases if str(c["bundle"]) in replies],
        Extractor(headers, retry_wait=0.0, attempts=attempts),
        info,
        ReplyLog(replies),
    )


def model_plan(args: argparse.Namespace, cases: list[Bundle]) -> Plan:
    """Set up a live model run on the key named by ``--api-key-env``.

    Raises:
        SetupError: No provider, model or key.
    """
    info = model_settings(args, os.environ)
    headers = model_headers(info, os.environ, args.api_key_env)
    extractor = Extractor(headers, pause=args.pause, retries=max(0, args.retries))
    return Plan(cases, extractor, info, ReplyLog() if args.record else None)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the evaluation and emit the scorecard; returns the exit status."""
    args = parse_args(argv)
    try:
        cases = select(args)
        if args.replay:
            plan = replay_plan(args, cases)
        elif args.extractor == "llm":
            plan = model_plan(args, cases)
        else:
            plan = Plan(cases)
    except SetupError as error:
        print(error, file=sys.stderr)
        return 2
    report = evaluate(plan.cases, plan.extractor, plan.log)
    if not plan.extractor.assisted:
        # Grade-weight extraction is scored offline on its own fixtures, with
        # the rules, so a model run's report stays about the model.
        report["weights"] = evaluate_weights()
    if plan.info is not None:
        report["extractor"] = plan.info
    if args.record and plan.log is not None and plan.info is not None:
        saved = {"extractor": plan.info, "replies": plan.log.replies}
        args.record.write_text(json.dumps(saved, indent=1) + "\n")
    text = json.dumps(report, indent=2) + "\n"
    if args.output:
        args.output.write_text(text)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
