"""Run the fixed scheduling benchmark and an optional LLM baseline.

The solver runs with a deterministic CP-SAT budget (one worker) so results
near the limit reproduce across machines; the wall-clock cap is only a guard.

The optional baseline asks an OpenRouter model to plan from the same confirmed
inputs. ``--baseline-mode single`` sends one request per case. ``--baseline-mode
repair`` sends that same first request, then returns the independent
validator's findings to the model verbatim and lets it retry up to
:data:`REPAIR_RETRIES` times. Both are scored by the same rules as the solver.

The separate ``triage`` block (``--split triage``, included in ``all``)
scores triage plans for overloaded requests against an exhaustive optimum
(see :mod:`evaluation.scheduling.triage`); the baseline does not take part.
Likewise the ``head_start`` block (``--split head_start``) scores plans with
work due after the window and replays weeks of daily replanning with and
without head starts (see :mod:`evaluation.scheduling.head_start`), and the
``staged`` block (``--split staged``) plans assignments split into ordered
stages through the intake adapter (see :mod:`evaluation.scheduling.staged`).
The ``rest`` block (``--split rest``) plans around the student's rest rules
(days off, meal times, earliest and latest study times), across DST changes
and with "allow this once" (see :mod:`evaluation.scheduling.rest`). The
``exam`` block (``--split exam``) spreads exam review over several days and
checks that deadline work is not harmed, with an advisory spacing metric
(see :mod:`evaluation.scheduling.exam`).
"""

import argparse
import json
import os
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, replace
from functools import partial
from importlib.metadata import version
from math import ceil
from pathlib import Path
from platform import python_version
from statistics import median
from time import perf_counter
from typing import Any, Literal

import httpx2
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from agent.llm import RequestLimits, post_within_deadline
from agent.providers import (
    OPENROUTER,
    Provider,
    UnknownProviderError,
    add_provider_arguments,
    api_key_for,
    selected_provider,
)
from scheduling.models import ScheduleRequest, Session, as_utc
from scheduling.replan import plan_changes, replan_schedule
from scheduling.validation import validate_schedule

from .cases import Scenario, evaluation_cases, stress_cases
from .exam import exam_cases, exam_summary, run_exam
from .head_start import (
    head_start_cases,
    head_start_summary,
    rolling_cases,
    run_head_start,
    run_rolling,
)
from .rest import rest_cases, rest_summary, run_rest
from .staged import run_staged, staged_cases, staged_summary
from .triage import run_triage, triage_cases, triage_summary

# Completion budget for every model and provider. Reasoning models count their
# hidden reasoning against ``max_tokens``; at 4,096 two free models spent it all
# thinking and returned no answer, so the comparison measured the cap. The
# largest answer (a stress-split plan) needs roughly 10,000 tokens, and every
# OpenRouter ``:free`` model allows at least 65,536. A reply that still stops
# for length is recorded as the ``token_limit`` failure.
BASELINE_MAX_TOKENS = 32768
# OpenRouter's documented ``reasoning`` request parameter: cap the reasoning
# tokens so the rest of ``max_tokens`` is left for the answer. ``effort`` did
# not stop a model from exhausting the budget; ``max_tokens`` did. Sent only to
# OpenRouter (Gemini's OpenAI endpoint has no such field) and recorded in the
# report as ``reasoning``.
BASELINE_REASONING: dict[str, int] = {"max_tokens": 8192}
# Per-phase httpx timeout (connect, read, write): how long a silent connection
# may stall. It does not bound the request, because a provider that keeps
# sending bytes while the model thinks resets the read timer.
BASELINE_PHASE_TIMEOUT_SECONDS = 30
# True total deadline for one request, enforced by streaming the reply. Slow
# reasoning models need minutes, so this is generous; it is recorded in the
# report as ``total_timeout_seconds``.
BASELINE_TOTAL_TIMEOUT_SECONDS = 180
# Deterministic CP-SAT work units per case, which with one worker fix every
# result, and a wall-clock guard that is only a safety net. The longest search
# (a chained-prerequisite stress replan) takes seconds, but a guard of two
# minutes is within reach of a heavily loaded machine, where it would cut that
# search short and change its plan, so the guard is an hour.
EVALUATION_DETERMINISTIC_LIMIT = 10.0
EVALUATION_WALL_LIMIT_SECONDS = 3600.0
BASELINE_PROMPT = """Create a complete schedule for the revised confirmed inputs.
Return one JSON object with status (feasible, infeasible, or unresolved) and
sessions. Each session has task_id, start, and end as timezone-aware ISO
timestamps. The supplied completed_sessions are recorded history: never schedule
over them. Put remaining work only in sessions. For infeasible or unresolved
outcomes, return an empty sessions array. Use 30-minute blocks, rounding each
remaining estimate up, and respect the planning window, current time, deadlines,
busy times, study windows, prerequisites, and local daily limits, including
completed time and logged_work minutes. Keep as many previous future blocks as
possible after satisfying those requirements."""
# Repair loop: how many times the model may retry after its first plan, and
# the messages that carry runtime evidence back to it. Only checks a deployed
# system could run without an oracle are returned: the validator's findings
# for a claimed plan and the overlap with recorded completed work. A claimed
# "infeasible" or "unresolved" has nothing to validate, so it is final.
REPAIR_RETRIES = 2
REPAIR_FEEDBACK = (
    "The independent validator rejected your plan. Fix every finding and "
    "return the complete corrected JSON object in the same format. Findings:"
)
INVALID_FEEDBACK = (
    "Your reply was not a valid plan object. Return one JSON object in the "
    "required format. Parser error:"
)
# A paced run waits out HTTP 429 up to this many times per request, using the
# provider's Retry-After (capped) or a default wait, before scoring the 429.
RATE_LIMIT_RETRIES = 3
RATE_LIMIT_DEFAULT_WAIT_SECONDS = 20.0
RATE_LIMIT_MAX_WAIT_SECONDS = 90.0
TOO_MANY_REQUESTS = 429
# Parser errors can be long; the model needs the gist, not every line.
MAX_PARSER_ERROR_CHARS = 2000
_REQUEST_JSON = TypeAdapter(ScheduleRequest)
_SESSION_JSON = TypeAdapter(tuple[Session, ...])


@dataclass(frozen=True)
class Attempt:
    """A solver or model outcome before applying the benchmark's scoring."""

    status: str
    sessions: tuple[Session, ...] = ()
    model_calls: int = 0
    tool_calls: int = 0
    failure: str | None = None
    usage: dict[str, int | float] | None = None
    # Repair loop only: requests made for this case, the first attempt (the
    # single-shot answer) and how long that first request took.
    attempts: int = 1
    first: "Attempt | None" = None
    elapsed_ms: float | None = None


class Pacer:
    """Space model requests so parallel baseline runs respect a rate limit.

    Each :meth:`wait` returns no sooner than ``min_interval`` seconds after the
    previous one. An interval of zero never waits. :meth:`backoff` waits out
    an HTTP 429 and counts it in ``rate_limited``.
    """

    def __init__(
        self,
        min_interval: float,
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Set the spacing and the clock and sleep to use."""
        self.min_interval = max(0.0, min_interval)
        self._sleep = sleep
        self._clock = clock
        self._last: float | None = None
        self.rate_limited = 0

    def backoff(self, retry_after: str | None) -> None:
        """Wait after a 429, honouring a numeric ``Retry-After`` within a cap."""
        try:
            seconds = float(retry_after) if retry_after else None
        except ValueError:
            seconds = None
        if seconds is None or not 0 <= seconds <= RATE_LIMIT_MAX_WAIT_SECONDS:
            seconds = RATE_LIMIT_DEFAULT_WAIT_SECONDS
        self.rate_limited += 1
        self._sleep(seconds)

    def wait(self) -> None:
        """Block until the next request slot."""
        if self._last is not None and self.min_interval > 0:
            remaining = self.min_interval - (self._clock() - self._last)
            if remaining > 0:
                self._sleep(remaining)
        self._last = self._clock()


@dataclass(frozen=True)
class Channel:
    """How baseline requests travel: a test transport and optional pacing.

    ``transport`` replaces the network in tests. With a ``pacer``, requests
    are spaced and an HTTP 429 is waited out (see :func:`_ask`).
    """

    transport: httpx2.BaseTransport | None = None
    pacer: Pacer | None = None


# The default channel: the real network, no pacing.
DIRECT = Channel()


@dataclass(frozen=True)
class CaseResult:
    """Recorded case-level evidence for one planner."""

    case_id: str
    split: str
    evidence: str
    expected_feasible: bool
    status: str
    correct_status: bool
    complete_valid: bool
    false_valid_claim: bool
    recorded_completed_work: bool
    completed_work_preserved: bool
    moved_sessions: int | None
    latency_ms: float
    model_calls: int
    tool_calls: int
    violations: tuple[str, ...]
    failure: str | None
    usage: dict[str, int | float] | None


def _keeps_history(history: Sequence[Session], sessions: Sequence[Session]) -> bool:
    """Report whether no proposed block overlaps a recorded completed block.

    History comes from the request, not from the planner's output, so a
    planner is never penalized for not echoing it. Unreadable timestamps
    count as overwriting history.
    """
    try:
        done = [(as_utc(block.start), as_utc(block.end)) for block in history]
        planned = [(as_utc(block.start), as_utc(block.end)) for block in sessions]
    except (OverflowError, ValueError):
        return False
    return not any(
        start < end_done and start_done < end
        for start, end in planned
        for start_done, end_done in done
    )


def assess(case: Scenario, attempt: Attempt, latency_ms: float) -> CaseResult:
    """Score the claim, proposed schedule, and history against independent evidence."""
    expected = case.witness is not None
    claimed = attempt.status in ("feasible", "optimal")
    issues = validate_schedule(case.request, attempt.sessions) if claimed else ()
    history = case.request.completed_sessions
    preserved = _keeps_history(history, attempt.sessions)
    valid = claimed and not issues and preserved
    correct = (
        valid if expected else attempt.status == "infeasible" and not attempt.sessions
    )
    moved = (
        len(plan_changes(case.previous, attempt.sessions, case.request.now).moved)
        if valid
        else None
    )
    return CaseResult(
        case_id=case.case_id,
        split=case.split,
        evidence=case.evidence,
        expected_feasible=expected,
        status=attempt.status,
        correct_status=correct,
        complete_valid=valid,
        false_valid_claim=claimed and not valid,
        recorded_completed_work=bool(history),
        completed_work_preserved=preserved,
        moved_sessions=moved,
        latency_ms=round(latency_ms, 3),
        model_calls=attempt.model_calls,
        tool_calls=attempt.tool_calls,
        violations=tuple(issue.code.value for issue in issues),
        failure=attempt.failure,
        usage=attempt.usage,
    )


def solver_attempt(case: Scenario) -> Attempt:
    """Replan from the same confirmed baseline passed to the comparison model."""
    outcome = replan_schedule(
        case.request,
        previous_sessions=case.previous,
        time_limit_seconds=EVALUATION_WALL_LIMIT_SECONDS,
        deterministic_time_limit=EVALUATION_DETERMINISTIC_LIMIT,
    )
    return Attempt(
        outcome.schedule.status.value, outcome.schedule.sessions, tool_calls=1
    )


def measure(
    cases: Sequence[Scenario], planner: Callable[[Scenario], Attempt]
) -> tuple[tuple[Scenario, Attempt, float], ...]:
    """Run the planner once per case and time it in milliseconds."""
    measured = []
    for case in cases:
        start = perf_counter()
        attempt = planner(case)
        measured.append((case, attempt, (perf_counter() - start) * 1000))
    return tuple(measured)


def run_cases(
    cases: Sequence[Scenario], planner: Callable[[Scenario], Attempt] = solver_attempt
) -> tuple[CaseResult, ...]:
    """Measure one planning attempt per case, then score it."""
    return tuple(
        assess(case, attempt, ms) for case, attempt, ms in measure(cases, planner)
    )


def summary(rows: Sequence[CaseResult]) -> dict[str, int | float | None]:
    """Report validity and status rates alongside latency and change counts."""
    feasible = [row for row in rows if row.expected_feasible]
    complete = sum(row.complete_valid for row in feasible)
    correct = sum(row.correct_status for row in rows)
    history = [row for row in rows if row.recorded_completed_work]
    times = sorted(row.latency_ms for row in rows)
    moves = [row.moved_sessions for row in rows if row.moved_sessions is not None]
    return {
        "cases": len(rows),
        "feasible_cases": len(feasible),
        "complete_valid_plans": complete,
        "feasible_plan_success_rate": complete / len(feasible) if feasible else None,
        "correct_status": correct,
        "feasibility_status_accuracy": correct / len(rows) if rows else None,
        "false_valid_claims": sum(row.false_valid_claim for row in rows),
        "completed_work_cases": len(history),
        "completed_work_preserved": sum(
            row.completed_work_preserved for row in history
        ),
        "latency_ms_p50": median(times) if times else None,
        "latency_ms_p95": times[ceil(0.95 * len(times)) - 1] if times else None,
        "moved_sessions": sum(moves),
        "plans_with_change_metrics": len(moves),
        "model_calls": sum(row.model_calls for row in rows),
        "tool_calls": sum(row.tool_calls for row in rows),
    }


class _ModelOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["feasible", "infeasible", "unresolved"]
    sessions: tuple[Session, ...]
    # Tolerated for older prompts; scoring reads history from the request.
    completed_sessions: tuple[Session, ...] = ()


class _Message(BaseModel):
    # Null when a reasoning model spent its whole budget before answering.
    content: str | None = None


class _Choice(BaseModel):
    message: _Message
    finish_reason: str | None = None


class _Usage(BaseModel):
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cost: float | None = None


class _Completion(BaseModel):
    choices: list[_Choice] = Field(min_length=1)
    usage: _Usage | None = None


@dataclass(frozen=True)
class _Reply:
    """A model reply that arrived: its text and the plan, if it parsed.

    ``error`` holds the parser's message when the text was not a plan.
    """

    content: str
    output: _ModelOutput | None
    error: str | None
    usage: dict[str, int | float] | None


def _messages(case: Scenario) -> list[dict[str, str]]:
    """Build the single-shot request: the prompt and the confirmed inputs."""
    inputs = {
        "request": _REQUEST_JSON.dump_python(
            case.request, mode="json", exclude={"_day_boundaries", "_completed_work"}
        ),
        "previous_sessions": _SESSION_JSON.dump_python(case.previous, mode="json"),
    }
    return [
        {"role": "system", "content": BASELINE_PROMPT},
        {"role": "user", "content": json.dumps(inputs)},
    ]


def _ask(
    messages: Sequence[dict[str, str]],
    *,
    model: str,
    api_key: str,
    provider: Provider,
    channel: Channel,
) -> _Reply | Attempt:
    """Send one request; return the reply, or a failed attempt if none arrived.

    With a ``channel.pacer``, the request waits for its slot and a 429 is retried up to
    :data:`RATE_LIMIT_RETRIES` times; retries are counted on the pacer, not as
    model calls, because no reply was produced.
    """
    payload = {
        "model": model,
        "temperature": 0,
        "max_tokens": BASELINE_MAX_TOKENS,
        "response_format": {"type": "json_object"},
        "messages": list(messages),
    }
    if provider.name == OPENROUTER.name:
        payload["reasoning"] = dict(BASELINE_REASONING)
    pacer = channel.pacer
    try:
        for retry in range(RATE_LIMIT_RETRIES + 1):
            if pacer is not None:
                pacer.wait()
            response = post_within_deadline(
                provider.url,
                headers=provider.request_headers(api_key),
                json=provider.request_body(payload),
                limits=RequestLimits(
                    BASELINE_PHASE_TIMEOUT_SECONDS, BASELINE_TOTAL_TIMEOUT_SECONDS
                ),
                transport=channel.transport,
            )
            if (
                pacer is None
                or response.status_code != TOO_MANY_REQUESTS
                or retry == RATE_LIMIT_RETRIES
            ):
                break
            pacer.backoff(response.headers.get("Retry-After"))
        response.raise_for_status()
        completion = _Completion.model_validate_json(response.content)
    except httpx2.TimeoutException:
        return Attempt("unresolved", model_calls=1, failure="provider_timeout")
    except httpx2.HTTPStatusError as error:
        return Attempt(
            "error", model_calls=1, failure=f"http_{error.response.status_code}"
        )
    except httpx2.RequestError:
        return Attempt("error", model_calls=1, failure="provider_unavailable")
    except ValidationError:
        return Attempt("invalid", model_calls=1, failure="invalid_response")
    return _read(completion)


def _read(completion: _Completion) -> _Reply | Attempt:
    """Turn a received completion into a reply, or a named failed attempt."""
    usage = completion.usage.model_dump(exclude_none=True) if completion.usage else None
    choice = completion.choices[0]
    if choice.finish_reason == "length":
        # The budget ran out (possibly on reasoning alone): no usable plan, and
        # a cap is not a planning failure, so name it instead of invalid_response.
        return Attempt("invalid", model_calls=1, failure="token_limit", usage=usage)
    content = choice.message.content
    if content is None:
        return Attempt(
            "invalid", model_calls=1, failure="invalid_response", usage=usage
        )
    try:
        output = _ModelOutput.model_validate_json(content)
    except ValidationError as error:
        return _Reply(content, None, str(error), usage)
    return _Reply(content, output, None, usage)


def _attempt_of(reply: _Reply | Attempt) -> Attempt:
    """Turn one reply into the attempt it represents on its own."""
    if isinstance(reply, Attempt):
        return reply
    if reply.output is None:
        return Attempt(
            "invalid", model_calls=1, failure="invalid_response", usage=reply.usage
        )
    return Attempt(
        reply.output.status, reply.output.sessions, model_calls=1, usage=reply.usage
    )


def openrouter_attempt(
    case: Scenario,
    *,
    model: str,
    api_key: str,
    provider: Provider = OPENROUTER,
    channel: Channel = DIRECT,
) -> Attempt:
    """Ask one model to plan from confirmed inputs, with no tools or retries.

    ``provider`` is any allowlisted OpenAI-compatible provider (the name stays
    from when OpenRouter was the only one).
    """
    return _attempt_of(
        _ask(
            _messages(case),
            model=model,
            api_key=api_key,
            provider=provider,
            channel=channel,
        )
    )


def _history_findings(
    history: Sequence[Session], sessions: Sequence[Session]
) -> list[dict[str, Any]]:
    """Name each planned block that overlaps recorded completed work."""
    return [
        {
            "code": "completed_session_overlap",
            "task_id": block.task_id,
            "day": None,
            "prerequisite_id": None,
        }
        for block in sessions
        if not _keeps_history(history, (block,))
    ]


def repair_feedback(case: Scenario, reply: _Reply) -> str | None:
    """Return the runtime evidence against a reply, or None if it stands.

    A claimed plan is checked by the independent validator and against the
    recorded completed work; every finding is returned as the validator
    reports it. Unparsable text gets the parser error. A claimed
    "infeasible" or "unresolved" carries no plan to check, so it stands.
    """
    if reply.output is None:
        error = (reply.error or "")[:MAX_PARSER_ERROR_CHARS]
        return f"{INVALID_FEEDBACK}\n{error}"
    if reply.output.status != "feasible":
        return None
    sessions = reply.output.sessions
    # Keep the repair prompt comparable with earlier evaluation runs.
    findings = [
        {
            "code": issue.code,
            "task_id": issue.task_id,
            "day": issue.day,
            "prerequisite_id": issue.prerequisite_id,
        }
        for issue in validate_schedule(case.request, sessions)
    ] + _history_findings(case.request.completed_sessions, sessions)
    if not findings:
        return None
    return f"{REPAIR_FEEDBACK}\n{json.dumps(findings, default=str)}"


def _add_usage(
    total: dict[str, int | float], usage: dict[str, int | float] | None
) -> dict[str, int | float]:
    """Sum token and cost counters across the requests for one case."""
    for key, value in (usage or {}).items():
        total[key] = total.get(key, 0) + value
    return total


def repair_attempt(
    case: Scenario,
    *,
    model: str,
    api_key: str,
    provider: Provider = OPENROUTER,
    channel: Channel = DIRECT,
) -> Attempt:
    """Plan, then return validator findings verbatim and retry up to K times.

    K is :data:`REPAIR_RETRIES`, so a case costs at most ``1 + K`` requests.

    The first request is identical to :func:`openrouter_attempt`'s, so the
    recorded ``first`` attempt is a paired single-shot answer. A provider
    failure ends the loop, since it carries no evidence about the plan. On a
    retry, the case keeps the last plan that did arrive (the one the model
    last presented), with ``failure`` set to ``retry_<failure>``, so an invalid
    plan is still scored as a false valid claim.
    """
    messages = _messages(case)
    usage: dict[str, int | float] = {}
    first: Attempt | None = None
    last: Attempt | None = None
    number = 0
    while True:
        number += 1
        start = perf_counter()
        reply = _ask(
            messages,
            model=model,
            api_key=api_key,
            provider=provider,
            channel=channel,
        )
        attempt = _attempt_of(reply)
        if first is None:
            first = replace(attempt, elapsed_ms=(perf_counter() - start) * 1000)
        usage = _add_usage(usage, attempt.usage)
        if isinstance(reply, Attempt) and last is not None:
            attempt = replace(last, failure=f"retry_{reply.failure}")
        else:
            last = attempt
        feedback = None if isinstance(reply, Attempt) else repair_feedback(case, reply)
        if feedback is None or number > REPAIR_RETRIES or isinstance(reply, Attempt):
            return replace(
                attempt,
                model_calls=number,
                attempts=number,
                usage=usage or None,
                first=first,
            )
        messages = [
            *messages,
            {"role": "assistant", "content": reply.content},
            {"role": "user", "content": feedback},
        ]


def _report(rows: Sequence[CaseResult]) -> dict[str, object]:
    return {
        "summary": {
            split: summary(tuple(row for row in rows if row.split == split))
            for split in sorted({row.split for row in rows})
        },
        "overall": summary(rows),
        "cases": [asdict(row) for row in rows],
    }


def _repair_fields(
    measured: Sequence[tuple[Scenario, Attempt, float]],
) -> dict[str, object]:
    """Score the paired first attempts and count requests per case."""
    firsts = [
        assess(
            case,
            attempt.first or attempt,
            (attempt.first.elapsed_ms if attempt.first else None) or ms,
        )
        for case, attempt, ms in measured
    ]
    counts = Counter(str(attempt.attempts) for _, attempt, _ in measured)
    total = sum(attempt.attempts for _, attempt, _ in measured)
    return {
        "repair_retries": REPAIR_RETRIES,
        "repair_feedback_prompt": REPAIR_FEEDBACK,
        "invalid_feedback_prompt": INVALID_FEEDBACK,
        "attempts": {
            "total": total,
            "mean": total / len(measured) if measured else None,
            "by_count": dict(sorted(counts.items())),
        },
        "first_attempt": {
            "summary": {
                split: summary(tuple(row for row in firsts if row.split == split))
                for split in sorted({row.split for row in firsts})
            },
            "overall": summary(firsts),
        },
        "first_attempt_cases": [
            {
                "case_id": row.case_id,
                "status": row.status,
                "complete_valid": row.complete_valid,
                "correct_status": row.correct_status,
                "failure": row.failure,
            }
            for row in firsts
        ],
    }


BaselineMode = Literal["single", "repair"]


@dataclass(frozen=True)
class BaselineSpec:
    """Which LLM baseline to run: model, provider and key, mode and pacing."""

    model: str | None
    provider: Provider = OPENROUTER
    key_env: str | None = None
    mode: BaselineMode = "single"
    min_call_interval: float = 0.0


def _baseline_report(
    cases: Sequence[Scenario], spec: BaselineSpec
) -> dict[str, object]:
    """Run the requested baseline over the cases, or say why it did not run."""
    model, provider, key_env, mode = spec.model, spec.provider, spec.key_env, spec.mode
    key = api_key_for(provider, os.environ, key_env)
    if not key:
        # Name the variable, never its value.
        return {
            "status": "not_run",
            "reason": f"{key_env or provider.key_env} is unavailable.",
        }
    if model is None:
        return {
            "status": "not_run",
            "reason": f"No {provider.label} model was requested.",
        }
    pacer = Pacer(spec.min_call_interval)
    attempt = repair_attempt if mode == "repair" else openrouter_attempt
    measured = measure(
        cases,
        partial(
            attempt,
            model=model,
            api_key=key,
            provider=provider,
            channel=Channel(pacer=pacer),
        ),
    )
    rows = tuple(assess(case, result, ms) for case, result, ms in measured)
    report: dict[str, object] = {
        "status": "run",
        "provider": provider.name,
        "mode": mode,
        "model": model,
        "temperature": 0,
        "max_tokens": BASELINE_MAX_TOKENS,
        "reasoning": BASELINE_REASONING if provider.name == OPENROUTER.name else None,
        "phase_timeout_seconds": BASELINE_PHASE_TIMEOUT_SECONDS,
        "total_timeout_seconds": BASELINE_TOTAL_TIMEOUT_SECONDS,
        "min_call_interval_seconds": pacer.min_interval,
        "rate_limited_retries": pacer.rate_limited,
        "system_prompt": BASELINE_PROMPT,
        **_report(rows),
    }
    if mode == "repair":
        report["cases"] = [
            {**asdict(row), "attempts": result.attempts}
            for row, (_, result, _) in zip(rows, measured, strict=True)
        ]
        report.update(_repair_fields(measured))
    return report


def main(argv: Sequence[str] | None = None) -> int:
    """Run every partition by default and emit a JSON report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--split",
        choices=(
            "all",
            "development",
            "held_out",
            "stress",
            "triage",
            "head_start",
            "staged",
            "rest",
            "exam",
        ),
        default="all",
    )
    parser.add_argument(
        "--baseline-model", help="Model ID (for --provider) for the optional baseline"
    )
    add_provider_arguments(parser)
    parser.add_argument(
        "--baseline-mode",
        choices=("single", "repair"),
        default="single",
        help="single: one request per case; repair: return validator findings "
        f"and retry up to {REPAIR_RETRIES} times",
    )
    parser.add_argument(
        "--min-call-interval",
        type=float,
        default=0.0,
        help="Minimum seconds between baseline requests (default 0)",
    )
    parser.add_argument(
        "--output", type=Path, help="Write the JSON report to this file"
    )
    args = parser.parse_args(argv)
    try:
        provider = selected_provider(os.environ, args.provider)
    except UnknownProviderError as error:
        parser.error(str(error))
    cases = tuple(
        case
        for case in (*evaluation_cases(), *stress_cases())
        if args.split in ("all", case.split)
    )
    report = {
        "runtime": {
            "python_version": python_version(),
            "ortools_version": version("ortools"),
        },
        "solver": {
            "name": "OR-Tools min-cost flow and CP-SAT",
            "deterministic_time_limit": EVALUATION_DETERMINISTIC_LIMIT,
            "wall_time_limit_seconds": EVALUATION_WALL_LIMIT_SECONDS,
            **_report(run_cases(cases)),
        },
        "baseline": _baseline_report(
            cases,
            BaselineSpec(
                args.baseline_model,
                provider,
                args.api_key_env,
                args.baseline_mode,
                args.min_call_interval,
            ),
        ),
    }
    if args.split in ("all", "triage"):
        triage = run_triage(
            triage_cases(),
            time_limit_seconds=EVALUATION_WALL_LIMIT_SECONDS,
            deterministic_limit=EVALUATION_DETERMINISTIC_LIMIT,
        )
        report["triage"] = {
            "summary": triage_summary(triage),
            "cases": [asdict(row) for row in triage],
        }
    if args.split in ("all", "head_start"):
        limits = {
            "time_limit_seconds": EVALUATION_WALL_LIMIT_SECONDS,
            "deterministic_limit": EVALUATION_DETERMINISTIC_LIMIT,
        }
        snapshots = run_head_start(head_start_cases(), **limits)
        rolling = run_rolling(rolling_cases(), **limits)
        report["head_start"] = {
            "summary": head_start_summary(snapshots, rolling),
            "cases": [asdict(row) for row in snapshots],
            "rolling": [asdict(row) for row in rolling],
        }
    if args.split in ("all", "staged"):
        staged = run_staged(
            staged_cases(),
            time_limit_seconds=EVALUATION_WALL_LIMIT_SECONDS,
            deterministic_limit=EVALUATION_DETERMINISTIC_LIMIT,
        )
        report["staged"] = {
            "summary": staged_summary(staged),
            "cases": [asdict(row) for row in staged],
        }
    if args.split in ("all", "exam"):
        exam = run_exam(
            exam_cases(),
            time_limit_seconds=EVALUATION_WALL_LIMIT_SECONDS,
            deterministic_limit=EVALUATION_DETERMINISTIC_LIMIT,
        )
        report["exam"] = {
            "summary": exam_summary(exam),
            "cases": [asdict(row) for row in exam],
        }
    if args.split in ("all", "rest"):
        rest = run_rest(
            rest_cases(),
            time_limit_seconds=EVALUATION_WALL_LIMIT_SECONDS,
            deterministic_limit=EVALUATION_DETERMINISTIC_LIMIT,
        )
        report["rest"] = {
            "summary": rest_summary(rest),
            "cases": [asdict(row) for row in rest],
        }
    data = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.write_text(data, encoding="utf-8")
    else:
        print(data, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
