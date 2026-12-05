"""Chat-completions client with tool calling, for OpenRouter or Gemini.

The agent talks to any tool-capable model through an OpenAI-compatible
endpoint. Which endpoint is decided by :mod:`agent.providers`, a fixed
allowlist in code (``DEADLINE_AGENT_PROVIDER`` picks one by name; no URL ever
comes from the environment). Messages and tool schemas use the OpenAI wire
format: ``{"role": ..., "content": ...}`` messages and
``{"type": "function", ...}`` tools. Every transport or parsing failure becomes
a :class:`ModelError` with a kind the turn loop can use to decide whether a
retry is worthwhile.

Gemini 3 attaches an opaque ``extra_content.google.thought_signature`` to its
tool calls and rejects later requests (HTTP 400) unless the same value is sent
back on the matching assistant message. The client therefore keeps
``extra_content`` on :class:`ToolCall` and the turn loop echoes it unchanged.
It is never shown to the student, stored in chat history or printed in a repr.

The running app builds one client per chat request from the student's own key
(see :mod:`agent.byok`). The key is held only by that client: it goes out in
the ``Authorization`` header and nowhere else. Errors carry fixed,
plain-language details and suppress the underlying exception, so no upstream
text (which could repeat the key) is chained into a traceback, and any reply
text that repeats the key is redacted.
"""

import json
import logging
import math
import os
from collections.abc import Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from enum import StrEnum
from threading import Event, Lock
from time import monotonic
from typing import Any, Literal, Protocol

import httpx2
from pydantic import BaseModel, Field, ValidationError, field_validator

from .providers import (
    OPENROUTER,
    Provider,
    UnknownProviderError,
    api_key_for,
    selected_provider,
)

LOG = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 30.0
# Upper bound on generated tokens per reply. Reasoning models count their
# hidden thinking against it: Gemini 3 Flash used all of a 2,048 cap thinking
# and cut every extension email mid-sentence (``finish_reason: length``); with
# 8,192, 3 of 3 replies were complete. Chat turns and the extension draft share
# this budget; document extraction asks for more (``intake.assisted``).
MAX_OUTPUT_TOKENS = 8192
# OpenRouter's separate reasoning cap, so a model that thinks at length still
# leaves half of ``MAX_OUTPUT_TOKENS`` for the visible answer. Sent to
# OpenRouter only (Gemini's OpenAI-compatible endpoint has no such field and
# the request would be refused), and only to models that reason by default:
# the field also turns reasoning on (see ``reasons_by_default``).
CHAT_REASONING_TOKENS = 4096
SERVER_ERROR = 500
BAD_REQUEST = 400
UNAUTHORIZED = 401
PAYMENT_REQUIRED = 402
FORBIDDEN = 403
TOO_MANY_REQUESTS = 429
REQUEST_TIMEOUT = 408
# Assistant-message fields some providers require echoed back unchanged.
REASONING_FIELDS = ("reasoning", "reasoning_details")
# Upper bound on one tool call's ``extra_content`` (a Gemini thought signature
# is a few KB); it is replayed in every later request, so it must stay bounded.
MAX_EXTRA_CONTENT_CHARS = 20_000

# A message or tool schema in the OpenAI-compatible JSON format.
Message = Mapping[str, Any]


@dataclass(frozen=True)
class RequestLimits:
    """How long one request may take.

    ``phase_seconds`` is the httpx timeout applied to connect, read and write
    separately; ``total_seconds`` is the true deadline for the whole exchange.
    """

    phase_seconds: float
    total_seconds: float


def post_within_deadline(
    url: str,
    *,
    headers: Mapping[str, str],
    json: Mapping[str, object],
    limits: RequestLimits,
    transport: httpx2.BaseTransport | None = None,
) -> httpx2.Response:
    """POST JSON and return the whole reply, enforcing a true total deadline.

    An httpx ``timeout`` limits connect, read and write separately, so a
    provider that keeps a connection alive by sending bytes while the model
    thinks resets the read timer forever and the request is unbounded. The
    exchange runs in a worker thread that streams the body and checks a
    monotonic deadline after every chunk, while the caller waits at most
    ``limits.total_seconds``. Past that, the caller gets
    :class:`httpx2.ReadTimeout`, which callers already treat as a timeout, even
    if the worker is blocked in a silent read; the worker then closes its
    stream the next time it wakes (at the latest when the phase timeout expires)
    and exits. The phase timeout, capped at the total, still applies so a
    connection that goes silent fails sooner.

    The reply's status and headers (for example ``Retry-After``) are returned
    on an ordinary :class:`httpx2.Response` whose body is already decoded.
    ``transport`` exists so tests can supply a mock transport.
    """
    request = httpx2.Request("POST", url, headers=headers, json=json)
    return send_within_deadline(request, limits=limits, transport=transport)


def send_within_deadline(
    request: httpx2.Request,
    *,
    limits: RequestLimits,
    transport: httpx2.BaseTransport | None = None,
) -> httpx2.Response:
    """Send any request and return the whole reply within ``limits.total_seconds``.

    The deadline machinery behind :func:`post_within_deadline`, for callers
    that need another method (the key check is a GET).
    """
    abandoned = Event()
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="model-request")
    future = pool.submit(_stream_reply, request, limits, transport, abandoned)
    try:
        return future.result(timeout=limits.total_seconds)
    except FutureTimeout:
        abandoned.set()
        raise httpx2.ReadTimeout(
            f"No complete reply within {limits.total_seconds:g} s."
        ) from None
    finally:
        # Do not wait for a worker that may still be blocked in a silent read.
        pool.shutdown(wait=False)


def _stream_reply(
    request: httpx2.Request,
    limits: RequestLimits,
    transport: httpx2.BaseTransport | None,
    abandoned: Event,
) -> httpx2.Response:
    """Stream one reply body, stopping once the deadline passes or the caller left."""
    total_seconds = limits.total_seconds
    deadline = monotonic() + total_seconds
    phase = httpx2.Timeout(min(limits.phase_seconds, total_seconds))
    with (
        httpx2.Client(timeout=phase, transport=transport) as client,
        closing(client.send(request, stream=True)) as response,
    ):
        chunks: list[bytes] = []
        for chunk in response.iter_bytes():
            chunks.append(chunk)
            if abandoned.is_set() or monotonic() >= deadline:
                raise httpx2.ReadTimeout(
                    f"No complete reply within {total_seconds:g} s.",
                    request=response.request,
                )
        # iter_bytes already decoded any Content-Encoding and the framing is
        # gone, so those headers would be wrong on the rebuilt response.
        kept = [
            (name, value)
            for name, value in response.headers.multi_items()
            if name.lower() not in {"content-encoding", "content-length"}
        ]
        return httpx2.Response(
            response.status_code,
            headers=kept,
            content=b"".join(chunks),
            request=response.request,
        )


class ModelErrorKind(StrEnum):
    """Why a model call failed, from the agent's point of view."""

    TIMEOUT = "timeout"
    RATE_LIMITED = "rate_limited"
    # The provider refused the credential itself (bad, revoked or expired key).
    KEY_REJECTED = "key_rejected"
    UNAVAILABLE = "unavailable"
    REJECTED = "rejected"
    MALFORMED = "malformed"
    # The reply hit the output cap (``finish_reason: length``) and is cut off.
    TRUNCATED = "token_limit"


RETRYABLE = frozenset(
    {
        ModelErrorKind.TIMEOUT,
        ModelErrorKind.RATE_LIMITED,
        ModelErrorKind.UNAVAILABLE,
        ModelErrorKind.MALFORMED,
    }
)


class ModelError(Exception):
    """A model call that produced no usable reply."""

    def __init__(
        self, kind: ModelErrorKind, detail: str, *, retry_after: float | None = None
    ) -> None:
        """Record the failure category, a student-safe description and any wait.

        ``retry_after`` is the provider's ``Retry-After`` in seconds, if sent.
        """
        super().__init__(detail)
        self.kind = kind
        self.detail = detail
        self.retry_after = retry_after

    @property
    def retryable(self) -> bool:
        """Report whether repeating the same call could plausibly succeed."""
        return self.kind in RETRYABLE


@dataclass(frozen=True)
class ToolCall:
    """One function call requested by the model. Arguments are raw JSON text.

    ``extra_content`` is provider data that must be sent back unchanged on the
    assistant message that echoes this call; Gemini 3 puts its thought
    signature there. It is excluded from ``repr`` and hashing so it does not
    reach logs.
    """

    id: str
    name: str
    arguments: str
    extra_content: Mapping[str, Any] | None = field(
        default=None, repr=False, hash=False
    )


@dataclass(frozen=True)
class Usage:
    """Token counts reported by the provider, when available."""

    prompt_tokens: int | None = None
    completion_tokens: int | None = None


@dataclass(frozen=True)
class ModelReply:
    """The assistant's text and any tool calls it requested.

    ``reasoning`` holds provider reasoning fields (``reasoning``,
    ``reasoning_details``) that must be echoed back on the assistant message
    so reasoning models can continue a tool-calling turn.
    """

    content: str
    tool_calls: tuple[ToolCall, ...] = ()
    usage: Usage | None = None
    reasoning: Mapping[str, Any] = field(default_factory=dict)
    # The provider's ``finish_reason`` (for example ``stop`` or ``tool_calls``),
    # kept for evaluation reports; the agent loop never branches on it.
    finish_reason: str | None = None


class ChatModel(Protocol):
    """Anything that can complete a tool-enabled chat turn."""

    name: str

    def complete(
        self, messages: Sequence[Message], tools: Sequence[Message]
    ) -> ModelReply:
        """Return the next assistant message or raise :class:`ModelError`."""
        ...


class _Function(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    arguments: str = Field(max_length=20_000)


class _ToolCall(BaseModel):
    # Gemini may send an empty id; the client then makes one up (see complete).
    id: str = Field(default="", max_length=200)
    type: Literal["function"] = "function"
    function: _Function
    extra_content: dict[str, Any] | None = None

    @field_validator("extra_content")
    @classmethod
    def _bounded(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        """Refuse provider data too large to replay on every later request."""
        if value is not None and len(json.dumps(value)) > MAX_EXTRA_CONTENT_CHARS:
            raise ValueError("extra_content is too large")
        return value


class _Part(BaseModel):
    type: str
    text: str | None = None


class _Message(BaseModel):
    # Some providers send content as a list of typed parts instead of a string.
    content: str | list[_Part] | None = None
    # Some OpenAI-compatible providers send null instead of an empty list.
    tool_calls: list[_ToolCall] | None = Field(default=None, max_length=16)
    reasoning: str | None = None
    reasoning_details: list[Any] | None = None

    def text(self) -> str:
        """Return the message text, joining text parts when content is a list."""
        if isinstance(self.content, list):
            return "".join(
                part.text or "" for part in self.content if part.type == "text"
            )
        return self.content or ""

    def reasoning_fields(self) -> dict[str, Any]:
        """Return the reasoning fields that were present, for echoing back."""
        return {
            name: getattr(self, name)
            for name in REASONING_FIELDS
            if getattr(self, name) is not None
        }


class _Choice(BaseModel):
    message: _Message
    finish_reason: str | None = None


class _Usage(BaseModel):
    prompt_tokens: int | None = None
    completion_tokens: int | None = None


class _Completion(BaseModel):
    choices: list[_Choice] = Field(min_length=1)
    usage: _Usage | None = None


class _CatalogReasoning(BaseModel):
    mandatory: bool = False
    default_enabled: bool = False


class _CatalogModel(BaseModel):
    id: str
    reasoning: _CatalogReasoning | None = None


# Seconds to wait for the public model catalog, before retrying after it
# failed, and before a good copy is fetched again. A failure only means "send no
# reasoning cap" for that long; a refresh keeps a model that stopped reasoning
# by default from being capped (and so switched on) indefinitely.
CATALOG_TIMEOUT_SECONDS = 5.0
CATALOG_RETRY_SECONDS = 300.0
CATALOG_TTL_SECONDS = 86_400.0
# OpenRouter routing suffixes the catalog does not list; the model behind one
# reasons exactly like the plain ID.
ROUTING_SUFFIXES = (":nitro", ":floor", ":online", ":exacto")


class _CatalogCache:
    """Process-wide answer to "does this model reason by default?".

    ``reasons`` maps a model ID to that answer, from OpenRouter's catalog;
    ``None`` means not fetched yet, expired, or the last fetch failed.
    ``fetched_at`` and ``failed_at`` are monotonic times of the last good and
    last failed fetch. Primed catalogs (tests, offline replays) never expire.
    """

    lock = Lock()
    reasons: dict[str, bool] | None = None
    fetched_at: float | None = None
    failed_at: float | None = None


def prime_reasoning_catalog(catalog: Mapping[str, bool] | None) -> None:
    """Replace the cached catalog (``None`` forgets it); it never expires.

    For tests and for offline runs that must not reach the network.
    """
    with _CatalogCache.lock:
        _CatalogCache.reasons = None if catalog is None else dict(catalog)
        _CatalogCache.fetched_at = None
        _CatalogCache.failed_at = None


@contextmanager
def offline_reasoning_catalog() -> Iterator[None]:
    """Run with an empty catalog (no fetch, no cap), then restore the old state.

    For offline replays, whose saved replies make the request body irrelevant.
    """
    with _CatalogCache.lock:
        saved = (
            _CatalogCache.reasons,
            _CatalogCache.fetched_at,
            _CatalogCache.failed_at,
        )
    prime_reasoning_catalog({})
    try:
        yield
    finally:
        with _CatalogCache.lock:
            (
                _CatalogCache.reasons,
                _CatalogCache.fetched_at,
                _CatalogCache.failed_at,
            ) = saved


def _fetch_catalog(url: str) -> dict[str, bool]:
    """Fetch the public catalog: model ID -> reasons by default (or always).

    Entries are validated one at a time so a single malformed one is skipped
    instead of voiding the whole catalog. The request is unauthenticated and
    uses the real network, never a model transport that tests or evaluation
    replays substitute for the provider.
    """
    seconds = CATALOG_TIMEOUT_SECONDS
    response = send_within_deadline(
        httpx2.Request("GET", url), limits=RequestLimits(seconds, seconds)
    )
    response.raise_for_status()
    data = response.json()["data"]
    if not isinstance(data, list):
        # Not a listing: fail the fetch (retried soon) rather than cache "empty".
        raise TypeError("model catalog data is not a list")
    reasons: dict[str, bool] = {}
    for raw in data:
        try:
            entry = _CatalogModel.model_validate(raw)
        except ValidationError:
            continue
        reasoning = entry.reasoning
        reasons[entry.id] = reasoning is not None and (
            reasoning.mandatory or reasoning.default_enabled
        )
    return reasons


def reasons_by_default(provider: Provider, model: str) -> bool:
    """Say whether ``model`` thinks without being asked to.

    OpenRouter treats ``reasoning.max_tokens`` as "turn reasoning on", so a cap
    sent to a model that would not otherwise reason makes every turn spend the
    student's tokens and time on thinking. The cap is therefore sent only to a
    model the public catalog lists as reasoning by default (or always), looked
    up by its ID with any routing suffix such as ``:nitro`` removed if the full
    ID is not listed. The catalog needs no key; it is fetched on first use and
    again after ``CATALOG_TTL_SECONDS``. An unlisted model, a provider without
    a catalog or a failed fetch (retried after ``CATALOG_RETRY_SECONDS``) all
    answer ``False``: no cap, no opt-in.
    """
    if provider.models_url is None:
        return False
    with _CatalogCache.lock:
        now = monotonic()
        fetched_at, failed_at = _CatalogCache.fetched_at, _CatalogCache.failed_at
        if fetched_at is not None and now - fetched_at >= CATALOG_TTL_SECONDS:
            _CatalogCache.reasons = None
        if _CatalogCache.reasons is None and (
            failed_at is None or now - failed_at >= CATALOG_RETRY_SECONDS
        ):
            try:
                _CatalogCache.reasons = _fetch_catalog(provider.models_url)
            except (httpx2.HTTPError, ValueError, KeyError, TypeError):
                LOG.warning("OpenRouter model catalog unavailable; no reasoning cap")
                _CatalogCache.failed_at = now
            else:
                _CatalogCache.fetched_at = now
        reasons = _CatalogCache.reasons or {}
    if model in reasons:
        return reasons[model]
    for suffix in ROUTING_SUFFIXES:
        if model.endswith(suffix):
            return reasons.get(model.removesuffix(suffix), False)
    return False


# Student-facing text for a reply that hit the output cap.
CUT_OFF = "The model's reply was cut off — try again or pick another model."
REDACTED = "[redacted]"


def redact(text: str, secret: str) -> str:
    """Replace each occurrence of ``secret`` in ``text`` (no-op if it is empty)."""
    return text.replace(secret, REDACTED) if secret else text


class ChatCompletionsModel:
    """A tool-calling model reached through an allowlisted provider.

    The API key is private: it is not in ``repr`` and only ever leaves the
    process in the provider request's ``Authorization`` header.
    """

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        provider: Provider = OPENROUTER,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx2.BaseTransport | None = None,
    ) -> None:
        """Store the credentials and model ID; no request is made yet.

        ``max_output_tokens`` caps each reply. It starts at the chat default;
        document extraction (:mod:`intake.assisted`) raises it and puts
        request fields such as a reasoning budget in ``extra_body``, which
        never overrides a field this client sets.
        """
        self.name = model
        self.provider = provider
        self._api_key = api_key
        self._timeout = timeout_seconds
        self._transport = transport
        self.max_output_tokens = MAX_OUTPUT_TOKENS
        self.extra_body: dict[str, Any] = (
            {"reasoning": {"max_tokens": CHAT_REASONING_TOKENS}}
            if provider is OPENROUTER
            else {}
        )

    def __repr__(self) -> str:
        """Name the provider and model, never the key."""
        provider, model = self.provider.name, self.name
        return f"ChatCompletionsModel(provider={provider!r}, model={model!r})"

    def _send(self, payload: Mapping[str, Any]) -> _Completion | ModelError:
        """POST one request; return the parsed completion or a fixed-text failure."""
        try:
            response = post_within_deadline(
                self.provider.url,
                headers=self.provider.request_headers(self._api_key),
                json=self.provider.request_body(payload),
                limits=RequestLimits(self._timeout, self._timeout),
                transport=self._transport,
            )
            response.raise_for_status()
            return _Completion.model_validate_json(response.content)
        except httpx2.TimeoutException:
            kind, detail = ModelErrorKind.TIMEOUT, "The model did not answer in time."
        except httpx2.HTTPStatusError as error:
            return status_error(error.response, self.provider)
        except httpx2.RequestError as error:
            LOG.debug("Model request failed: %s", type(error).__name__)
            kind = ModelErrorKind.UNAVAILABLE
            detail = "The model service could not be reached."
        except ValidationError:
            kind = ModelErrorKind.MALFORMED
            detail = "The model returned a malformed response."
        return ModelError(kind, detail)

    def complete(
        self, messages: Sequence[Message], tools: Sequence[Message]
    ) -> ModelReply:
        """Send one deterministic chat-completions request with the tool list."""
        extras = dict(self.extra_body)
        if "reasoning" in extras and not reasons_by_default(self.provider, self.name):
            # A reasoning cap would switch thinking on for this model.
            del extras["reasoning"]
        payload: dict[str, Any] = {
            **extras,
            "model": self.name,
            "messages": list(messages),
            "temperature": 0,
            "max_tokens": self.max_output_tokens,
        }
        if tools:
            payload["tools"] = list(tools)
            payload["tool_choice"] = "auto"
        completion = self._send(payload)
        if isinstance(completion, ModelError):
            # Raised outside the ``except`` blocks so neither ``__cause__`` nor
            # ``__context__`` holds the transport error, whose request carries
            # the key in its headers and whose text could repeat it.
            raise completion
        if completion.choices[0].finish_reason == "length":
            # Cut off at the output cap: the text (or tool-call JSON) stops
            # mid-way, so it must never be used as if it were complete.
            raise ModelError(ModelErrorKind.TRUNCATED, CUT_OFF)
        message = completion.choices[0].message
        usage = completion.usage
        key = self._api_key
        return ModelReply(
            content=redact(message.text(), key),
            tool_calls=tuple(
                ToolCall(
                    # An id the provider left empty still has to be unique and
                    # non-empty, because the tool result must name it.
                    call.id or f"call-{index}",
                    redact(call.function.name, key),
                    redact(call.function.arguments, key),
                    call.extra_content,
                )
                for index, call in enumerate(message.tool_calls or ())
            ),
            usage=None
            if usage is None
            else Usage(usage.prompt_tokens, usage.completion_tokens),
            reasoning=message.reasoning_fields(),
            finish_reason=completion.choices[0].finish_reason,
        )


def _retry_after(value: str | None) -> float | None:
    """Read a ``Retry-After`` header as seconds from now, or None if unusable.

    The header is either a number of seconds or an HTTP date; a date in the
    past means no wait.
    """
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            moment = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        return max(0.0, (moment - datetime.now(UTC)).total_seconds())
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def _retry_delay(response: httpx2.Response) -> float | None:
    """Read Google's ``RetryInfo.retryDelay`` (for example ``"34s"``) from a body.

    Gemini sends the wait inside the error JSON, which is either an object or a
    one-item list, rather than in a ``Retry-After`` header. Anything that does
    not match that shape means no known wait.
    """
    details = _error_body(response).get("details")
    for item in details if isinstance(details, list) else ():
        delay = item.get("retryDelay") if isinstance(item, dict) else None
        if isinstance(delay, str) and delay.endswith("s"):
            return _retry_after(delay[:-1])
    return None


def _error_body(response: httpx2.Response) -> dict[str, Any]:
    """Return the ``error`` object of a provider error reply, or ``{}``.

    Google wraps it in a one-item list; OpenRouter sends a plain object.
    """
    try:
        body = response.json()
    except ValueError:
        return {}
    if isinstance(body, list) and body:
        body = body[0]
    error = body.get("error") if isinstance(body, dict) else None
    return error if isinstance(error, dict) else {}


def _names_the_key(response: httpx2.Response) -> bool:
    """Report whether a 400 reply blames the API key (Gemini's invalid-key reply).

    Only the classification is used; the provider's text is never shown.
    """
    error = _error_body(response)
    message = error.get("message")
    if isinstance(message, str) and "api key" in message.lower():
        return True
    details = error.get("details")
    return any(
        isinstance(item, dict) and item.get("reason") == "API_KEY_INVALID"
        for item in (details if isinstance(details, list) else ())
    )


def status_error(response: httpx2.Response, provider: Provider) -> ModelError:
    """Classify an HTTP error reply in plain language that names the student's key.

    401, and a 400 or 403 whose error names the API key (Gemini's "API key not
    valid"), mean the key itself was refused. Other 403s (OpenRouter's
    moderation flag, a region or API that is not enabled) are not blamed on
    the key. 402 means the account has no credit for a paid model; 429 means
    the key's own rate limit.
    """
    status = response.status_code
    label = provider.label
    if status == UNAUTHORIZED or (
        status in {BAD_REQUEST, FORBIDDEN} and _names_the_key(response)
    ):
        return ModelError(
            ModelErrorKind.KEY_REJECTED,
            f"Your {label} key was rejected — check it in Settings.",
        )
    if status == PAYMENT_REQUIRED:
        return ModelError(
            ModelErrorKind.REJECTED,
            f"Your {label} account has no credit for this model — "
            "choose a free model in Settings.",
        )
    if status == TOO_MANY_REQUESTS:
        wait = _retry_after(response.headers.get("Retry-After"))
        return ModelError(
            ModelErrorKind.RATE_LIMITED,
            f"Your {label} key hit its rate limit; try again in a minute.",
            retry_after=_retry_delay(response) if wait is None else wait,
        )
    if status == REQUEST_TIMEOUT:
        return ModelError(ModelErrorKind.TIMEOUT, "The model did not answer in time.")
    if status >= SERVER_ERROR:
        return ModelError(
            ModelErrorKind.UNAVAILABLE, f"The model service failed (HTTP {status})."
        )
    return ModelError(
        ModelErrorKind.REJECTED, f"The model service rejected the request ({status})."
    )


def model_from_env(
    environ: Mapping[str, str] | None = None,
    *,
    provider: str | None = None,
    api_key_env: str | None = None,
) -> ChatCompletionsModel | None:
    """Build a model from server environment variables, for offline tools only.

    The running app never calls this: every chat turn uses the student's own
    key (:mod:`agent.byok`). The evaluation, smoke and transcript scripts do.

    ``DEADLINE_AGENT_PROVIDER`` (``openrouter``, the default, or ``gemini``)
    picks the provider from the fixed allowlist in :mod:`agent.providers`.
    The credential is read from the provider's variable (``OPENROUTER_API_KEY``
    or ``GEMINI_API_KEY``) and ``DEADLINE_AGENT_MODEL`` names the model; Gemini
    defaults to ``gemini-3-flash-preview``, OpenRouter has no default.
    ``DEADLINE_AGENT_TIMEOUT`` optionally overrides the per-call timeout.

    ``provider`` and ``api_key_env`` override the first two settings for the
    evaluation CLIs (``api_key_env`` is a variable *name*, for example
    ``GEMINI_API_KEY_3``). An unknown provider name leaves the agent
    unconfigured rather than guessing.
    """
    env = os.environ if environ is None else environ
    try:
        chosen = selected_provider(env, provider)
    except UnknownProviderError:
        LOG.warning("DEADLINE_AGENT_PROVIDER is not a supported provider.")
        return None
    key = api_key_for(chosen, env, api_key_env)
    model = env.get("DEADLINE_AGENT_MODEL", "").strip() or chosen.default_model
    if not key or not model:
        return None
    return ChatCompletionsModel(
        api_key=key, model=model, provider=chosen, timeout_seconds=timeout_from_env(env)
    )


def timeout_from_env(environ: Mapping[str, str] | None = None) -> float:
    """Return ``DEADLINE_AGENT_TIMEOUT`` seconds per model call, or the default.

    Values that are not numbers or fall outside 0 to 120 use the default.
    """
    env = os.environ if environ is None else environ
    try:
        timeout = float(env.get("DEADLINE_AGENT_TIMEOUT", DEFAULT_TIMEOUT_SECONDS))
    except ValueError:
        return DEFAULT_TIMEOUT_SECONDS
    if not 0 < timeout <= DEFAULT_TIMEOUT_SECONDS * 4:
        return DEFAULT_TIMEOUT_SECONDS
    return timeout
