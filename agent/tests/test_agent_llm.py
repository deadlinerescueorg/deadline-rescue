"""Tests for the OpenRouter tool-calling client and its error mapping."""

import json
import unittest
from collections.abc import Mapping
from unittest.mock import patch

import httpx2

from agent import llm
from agent.llm import (
    CATALOG_RETRY_SECONDS,
    CATALOG_TTL_SECONDS,
    CHAT_REASONING_TOKENS,
    MAX_OUTPUT_TOKENS,
    ChatCompletionsModel,
    ModelError,
    ModelErrorKind,
    model_from_env,
    offline_reasoning_catalog,
    prime_reasoning_catalog,
    reasons_by_default,
)
from agent.providers import GEMINI, GEMINI_URL, OPENROUTER, OPENROUTER_URL

REQUEST = httpx2.Request("POST", OPENROUTER_URL)
TOOLS = [{"type": "function", "function": {"name": "get_workspace", "parameters": {}}}]


def completion(message: Mapping[str, object], usage: bool = True) -> httpx2.Response:
    """Build a provider response carrying one assistant message."""
    body: dict[str, object] = {"choices": [{"message": message}]}
    if usage:
        body["usage"] = {"prompt_tokens": 12, "completion_tokens": 3}
    return httpx2.Response(200, request=REQUEST, json=body)


class ChatCompletionsModelTests(unittest.TestCase):
    """Exercise request construction and response parsing with a mocked transport."""

    def setUp(self) -> None:
        """Create a client with a placeholder credential."""
        self.model = ChatCompletionsModel(api_key="test-key", model="vendor/model:free")

    def test_sends_tools_and_parses_tool_calls(self) -> None:
        """Tool calls come back with raw JSON arguments and usage counts."""
        message = {
            "content": None,
            "tool_calls": [
                {
                    "id": "call-1",
                    "type": "function",
                    "function": {"name": "get_workspace", "arguments": "{}"},
                }
            ],
        }
        with patch(
            "agent.llm.post_within_deadline", return_value=completion(message)
        ) as post:
            reply = self.model.complete([{"role": "user", "content": "hi"}], TOOLS)
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["model"], "vendor/model:free")
        self.assertEqual(payload["tools"], TOOLS)
        self.assertEqual(payload["tool_choice"], "auto")
        self.assertEqual(payload["temperature"], 0)
        self.assertEqual(
            post.call_args.kwargs["headers"], {"Authorization": "Bearer test-key"}
        )
        self.assertEqual(reply.content, "")
        self.assertEqual(reply.tool_calls[0].name, "get_workspace")
        self.assertEqual(reply.tool_calls[0].arguments, "{}")
        assert reply.usage is not None
        self.assertEqual(reply.usage.prompt_tokens, 12)

    def test_plain_reply_without_tools_or_usage(self) -> None:
        """A text reply omits tool fields from the request when none are given."""
        response = completion({"content": "Hello"}, usage=False)
        with patch("agent.llm.post_within_deadline", return_value=response) as post:
            reply = self.model.complete([{"role": "user", "content": "hi"}], [])
        self.assertNotIn("tools", post.call_args.kwargs["json"])
        self.assertEqual(reply.content, "Hello")
        self.assertEqual(reply.tool_calls, ())
        self.assertIsNone(reply.usage)

    def test_finish_reason_is_kept_on_the_reply(self) -> None:
        """The provider's finish_reason reaches the reply for evaluation reports."""
        body = {"choices": [{"message": {"content": "Hi"}, "finish_reason": "stop"}]}
        response = httpx2.Response(200, request=REQUEST, json=body)
        with patch("agent.llm.post_within_deadline", return_value=response):
            reply = self.model.complete([{"role": "user", "content": "hi"}], [])
        self.assertEqual(reply.finish_reason, "stop")

    def test_failures_map_to_error_kinds(self) -> None:
        """Transport, status and parsing failures become typed model errors."""
        cases: list[tuple[object, ModelErrorKind, bool]] = [
            (httpx2.ReadTimeout("slow"), ModelErrorKind.TIMEOUT, True),
            (httpx2.ConnectError("down"), ModelErrorKind.UNAVAILABLE, True),
            (httpx2.Response(429, request=REQUEST), ModelErrorKind.RATE_LIMITED, True),
            (httpx2.Response(503, request=REQUEST), ModelErrorKind.UNAVAILABLE, True),
            (httpx2.Response(401, request=REQUEST), ModelErrorKind.KEY_REJECTED, False),
            (httpx2.Response(402, request=REQUEST), ModelErrorKind.REJECTED, False),
            (httpx2.Response(404, request=REQUEST), ModelErrorKind.REJECTED, False),
            (
                httpx2.Response(200, request=REQUEST, text="not json"),
                ModelErrorKind.MALFORMED,
                True,
            ),
            (
                httpx2.Response(200, request=REQUEST, json={"choices": []}),
                ModelErrorKind.MALFORMED,
                True,
            ),
        ]
        for outcome, kind, retryable in cases:
            with self.subTest(kind=kind, outcome=repr(outcome)):
                mock = (
                    {"side_effect": outcome}
                    if isinstance(outcome, Exception)
                    else {"return_value": outcome}
                )
                with (
                    patch("agent.llm.post_within_deadline", **mock),
                    self.assertRaises(ModelError) as caught,
                ):
                    self.model.complete([], [])
                self.assertEqual(caught.exception.kind, kind)
                self.assertEqual(caught.exception.retryable, retryable)
                self.assertNotIn("test-key", caught.exception.detail)

    def test_rejects_oversized_tool_arguments(self) -> None:
        """Arguments beyond the size cap are malformed rather than executed."""
        message = {
            "tool_calls": [
                {
                    "id": "call-1",
                    "function": {
                        "name": "parse_instructions",
                        "arguments": json.dumps({"text": "x" * 25_000}),
                    },
                }
            ]
        }
        with (
            patch("agent.llm.post_within_deadline", return_value=completion(message)),
            self.assertRaises(ModelError) as caught,
        ):
            self.model.complete([], [])
        self.assertEqual(caught.exception.kind, ModelErrorKind.MALFORMED)


class ProviderQuirkTests(unittest.TestCase):
    """Real providers vary: reasoning fields, content parts, 408 and Retry-After."""

    def setUp(self) -> None:
        """Create a client with a placeholder credential."""
        self.model = ChatCompletionsModel(api_key="test-key", model="vendor/model:free")

    def test_requests_bound_the_output_length(self) -> None:
        """Every request carries max_tokens."""
        with patch(
            "agent.llm.post_within_deadline", return_value=completion({"content": "x"})
        ) as post:
            self.model.complete([], [])
        self.assertEqual(post.call_args.kwargs["json"]["max_tokens"], MAX_OUTPUT_TOKENS)

    def test_content_parts_are_joined(self) -> None:
        """A list of text parts becomes one string; other parts are ignored."""
        message = {
            "content": [
                {"type": "text", "text": "Hello "},
                {"type": "image_url", "image_url": {"url": "x"}},
                {"type": "text", "text": "there."},
            ]
        }
        with patch("agent.llm.post_within_deadline", return_value=completion(message)):
            reply = self.model.complete([], [])
        self.assertEqual(reply.content, "Hello there.")

    def test_reasoning_fields_are_kept_for_echoing(self) -> None:
        """Reasoning text and details come back so the loop can echo them."""
        details = [{"type": "reasoning.text", "text": "think"}]
        message = {
            "content": "ok",
            "reasoning": "think",
            "reasoning_details": details,
        }
        with patch("agent.llm.post_within_deadline", return_value=completion(message)):
            reply = self.model.complete([], [])
        self.assertEqual(
            reply.reasoning, {"reasoning": "think", "reasoning_details": details}
        )
        with patch(
            "agent.llm.post_within_deadline", return_value=completion({"content": "ok"})
        ):
            self.assertEqual(self.model.complete([], []).reasoning, {})

    def test_request_timeout_status_is_a_timeout(self) -> None:
        """HTTP 408 is retryable like a transport timeout."""
        with (
            patch(
                "agent.llm.post_within_deadline",
                return_value=httpx2.Response(408, request=REQUEST),
            ),
            self.assertRaises(ModelError) as caught,
        ):
            self.model.complete([], [])
        self.assertEqual(caught.exception.kind, ModelErrorKind.TIMEOUT)

    def test_retry_after_is_parsed_from_rate_limits(self) -> None:
        """Seconds and HTTP dates are read; junk is ignored."""
        cases: tuple[tuple[dict[str, str], float | None], ...] = (
            ({"Retry-After": "7"}, 7.0),
            ({"Retry-After": "2.5"}, 2.5),
            ({"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"}, 0.0),
            ({"Retry-After": "soon"}, None),
            ({"Retry-After": "-4"}, None),
            ({}, None),
        )
        for headers, expected in cases:
            with self.subTest(headers=headers):
                response = httpx2.Response(429, request=REQUEST, headers=headers)
                with (
                    patch("agent.llm.post_within_deadline", return_value=response),
                    self.assertRaises(ModelError) as caught,
                ):
                    self.model.complete([], [])
                self.assertEqual(caught.exception.kind, ModelErrorKind.RATE_LIMITED)
                self.assertEqual(caught.exception.retry_after, expected)


class ModelFromEnvTests(unittest.TestCase):
    """Configuration comes only from the environment."""

    def test_requires_key_and_model(self) -> None:
        """Missing settings leave the agent unconfigured."""
        self.assertIsNone(model_from_env({}))
        self.assertIsNone(model_from_env({"OPENROUTER_API_KEY": "k"}))
        self.assertIsNone(model_from_env({"DEADLINE_AGENT_MODEL": "m"}))
        self.assertIsNone(
            model_from_env({"OPENROUTER_API_KEY": " ", "DEADLINE_AGENT_MODEL": "m"})
        )

    def test_builds_model_with_bounded_timeout(self) -> None:
        """A valid timeout is used and invalid ones fall back to the default."""
        base = {"OPENROUTER_API_KEY": "k", "DEADLINE_AGENT_MODEL": "vendor/m"}
        model = model_from_env(base | {"DEADLINE_AGENT_TIMEOUT": "12"})
        assert model is not None
        self.assertEqual(model.name, "vendor/m")
        self.assertEqual(model._timeout, 12.0)
        for bad in ("abc", "0", "-3", "1000"):
            with self.subTest(timeout=bad):
                fallback = model_from_env(base | {"DEADLINE_AGENT_TIMEOUT": bad})
                assert fallback is not None
                self.assertEqual(fallback._timeout, 30.0)


class NullFieldTests(unittest.TestCase):
    """Some OpenAI-compatible providers send null for absent lists."""

    def test_null_tool_calls_and_usage_fields(self) -> None:
        """Null tool_calls and usage counts parse as empty and None."""
        response = httpx2.Response(
            200,
            request=REQUEST,
            json={
                "choices": [{"message": {"content": "hi", "tool_calls": None}}],
                "usage": {"prompt_tokens": None, "completion_tokens": None},
            },
        )
        model = ChatCompletionsModel(api_key="k", model="m")
        with patch("agent.llm.post_within_deadline", return_value=response):
            reply = model.complete([], [])
        self.assertEqual((reply.content, reply.tool_calls), ("hi", ()))


def truncated(message: Mapping[str, object]) -> httpx2.Response:
    """A provider response whose generation hit the output cap."""
    body = {"choices": [{"message": message, "finish_reason": "length"}]}
    return httpx2.Response(200, request=REQUEST, json=body)


class OutputBudgetTests(unittest.TestCase):
    """Reasoning models spend the cap thinking; a cut-off reply is never usable."""

    def setUp(self) -> None:
        """Create an OpenRouter client with a placeholder credential."""
        self.model = ChatCompletionsModel(api_key="test-key", model="vendor/model:free")

    def test_the_budget_leaves_room_for_reasoning(self) -> None:
        """Gemini spent a 2048 cap on hidden reasoning and cut every reply."""
        self.assertGreaterEqual(MAX_OUTPUT_TOKENS, 8192)
        self.assertLess(CHAT_REASONING_TOKENS, MAX_OUTPUT_TOKENS)

    def _body(self, model: ChatCompletionsModel) -> dict[str, object]:
        """Return the JSON body ``model`` sends for one empty turn."""
        with patch(
            "agent.llm.post_within_deadline", return_value=completion({"content": "x"})
        ) as post:
            model.complete([], [])
        body: dict[str, object] = post.call_args.kwargs["json"]
        return body

    def test_only_openrouter_gets_the_reasoning_field(self) -> None:
        """OpenRouter caps reasoning separately; Gemini's endpoint must not see it."""
        prime_reasoning_catalog({"vendor/model:free": True})
        gemini = ChatCompletionsModel(
            api_key="test-key", model="gemini-3-flash-preview", provider=GEMINI
        )
        self.assertEqual(
            self._body(self.model)["reasoning"], {"max_tokens": CHAT_REASONING_TOKENS}
        )
        self.assertNotIn("reasoning", self._body(gemini))
        self.assertEqual(GEMINI_URL, gemini.provider.url)

    def test_a_default_off_model_is_never_switched_on(self) -> None:
        """``reasoning.max_tokens`` infers ``enabled``, so no field is sent."""
        prime_reasoning_catalog({"vendor/model:free": False})
        self.assertNotIn("reasoning", self._body(self.model))

    def test_an_unlisted_model_gets_no_reasoning_field(self) -> None:
        """Unknown is treated like "off": no cap, never an accidental opt-in."""
        prime_reasoning_catalog({"other/model": True})
        self.assertNotIn("reasoning", self._body(self.model))

    def test_the_catalog_decides_per_model(self) -> None:
        """Mandatory and default-on reasoners are capped; default-off ones are not."""
        catalog = {
            "reasoning": {"mandatory": False, "default_enabled": True},
            "forced": {"mandatory": True},
            "plain": {"mandatory": False, "default_enabled": False},
            "bare": {"mandatory": False},
            "none": None,
        }
        data = [
            {"id": f"v/{name}", "reasoning": value} for name, value in catalog.items()
        ]
        response = httpx2.Response(200, request=REQUEST, json={"data": data})
        with patch("agent.llm.send_within_deadline", return_value=response) as send:
            prime_reasoning_catalog(None)
            bodies = {
                name: self._body(ChatCompletionsModel(api_key="k", model=f"v/{name}"))
                for name in catalog
            }
        self.assertEqual(send.call_count, 1)
        capped = {name for name, body in bodies.items() if "reasoning" in body}
        self.assertEqual(capped, {"reasoning", "forced"})

    def test_an_unreachable_catalog_means_no_field_and_no_key(self) -> None:
        """A failed lookup falls back to "off" and sends no credentials."""
        prime_reasoning_catalog(None)
        failure = httpx2.ConnectError("down")
        with patch("agent.llm.send_within_deadline", side_effect=failure) as send:
            self.assertNotIn("reasoning", self._body(self.model))
            self.assertNotIn("reasoning", self._body(self.model))
        self.assertEqual(send.call_count, 1)
        request = send.call_args.args[0]
        self.assertEqual(request.method, "GET")
        self.assertNotIn("authorization", request.headers)
        self.assertNotIn("transport", send.call_args.kwargs)

    def test_the_catalog_never_goes_through_the_model_transport(self) -> None:
        """A replayed or recorded model transport must not see the catalog GET."""
        seen: list[httpx2.Request] = []

        def handle(request: httpx2.Request) -> httpx2.Response:
            seen.append(request)
            return completion({"content": "x"})

        model = ChatCompletionsModel(
            api_key="k",
            model="vendor/model:free",
            transport=httpx2.MockTransport(handle),
        )
        prime_reasoning_catalog(None)
        listing = httpx2.Response(200, request=REQUEST, json={"data": []})
        real_send = llm.send_within_deadline
        catalog_requests: list[httpx2.Request] = []

        def send(
            request: httpx2.Request,
            *,
            limits: llm.RequestLimits,
            transport: httpx2.BaseTransport | None = None,
        ) -> httpx2.Response:
            """Answer the catalog GET here and let the model POST run for real."""
            if request.method == "GET":
                catalog_requests.append(request)
                return listing
            return real_send(request, limits=limits, transport=transport)

        with patch("agent.llm.send_within_deadline", side_effect=send):
            model.complete([], [])
        self.assertEqual([r.url.host for r in catalog_requests], ["openrouter.ai"])
        self.assertEqual([r.method for r in seen], ["POST"])

    def test_one_malformed_catalog_entry_does_not_void_the_rest(self) -> None:
        """A drifted entry is skipped; the other models keep their answers."""
        data = [
            {"id": "v/bad", "reasoning": {"mandatory": None}},
            {"id": "v/good", "reasoning": {"default_enabled": True}},
        ]
        listing = httpx2.Response(200, request=REQUEST, json={"data": data})
        prime_reasoning_catalog(None)
        with patch("agent.llm.send_within_deadline", return_value=listing):
            self.assertTrue(reasons_by_default(OPENROUTER, "v/good"))
            self.assertFalse(reasons_by_default(OPENROUTER, "v/bad"))

    def test_a_catalog_that_is_not_a_listing_counts_as_unavailable(self) -> None:
        """A 200 reply of the wrong shape is a failed fetch, not a crash."""
        prime_reasoning_catalog(None)
        bodies: list[object] = [{"data": 3}, {"data": {}}, {"data": "x"}, {"nope": []}]
        bodies.append([1])
        for body in bodies:
            listing = httpx2.Response(200, request=REQUEST, json=body)
            with self.subTest(body=body):
                prime_reasoning_catalog(None)
                with patch("agent.llm.send_within_deadline", return_value=listing):
                    self.assertFalse(reasons_by_default(OPENROUTER, "v/good"))

    def test_the_offline_catalog_is_restored_afterwards(self) -> None:
        """A replay's empty catalog must not outlive it and cap-block live runs."""
        prime_reasoning_catalog({"v/m": True})
        with offline_reasoning_catalog():
            self.assertFalse(reasons_by_default(OPENROUTER, "v/m"))
        self.assertTrue(reasons_by_default(OPENROUTER, "v/m"))
        prime_reasoning_catalog(None)
        with offline_reasoning_catalog():
            pass
        listing = httpx2.Response(
            200,
            request=REQUEST,
            json={"data": [{"id": "v/m", "reasoning": {"mandatory": True}}]},
        )
        with patch("agent.llm.send_within_deadline", return_value=listing) as send:
            self.assertTrue(reasons_by_default(OPENROUTER, "v/m"))
        self.assertEqual(send.call_count, 1)

    def test_a_failed_fetch_is_retried_only_after_the_window(self) -> None:
        """No request per turn while down; one more once the window has passed."""
        prime_reasoning_catalog(None)
        failure = httpx2.ConnectError("down")
        with (
            patch("agent.llm.send_within_deadline", side_effect=failure) as send,
            patch("agent.llm.monotonic") as clock,
        ):
            clock.return_value = 1000.0
            reasons_by_default(OPENROUTER, "v/m")
            clock.return_value = 1000.0 + CATALOG_RETRY_SECONDS - 1
            reasons_by_default(OPENROUTER, "v/m")
            self.assertEqual(send.call_count, 1)
            clock.return_value = 1000.0 + CATALOG_RETRY_SECONDS
            reasons_by_default(OPENROUTER, "v/m")
            self.assertEqual(send.call_count, 2)

    def test_a_fetched_catalog_is_refreshed_after_its_lifetime(self) -> None:
        """A model that stopped reasoning by default loses the cap after a day."""
        first = {"data": [{"id": "v/m", "reasoning": {"default_enabled": True}}]}
        later = {"data": [{"id": "v/m", "reasoning": {"default_enabled": False}}]}
        replies = [
            httpx2.Response(200, request=REQUEST, json=first),
            httpx2.Response(200, request=REQUEST, json=later),
        ]
        prime_reasoning_catalog(None)
        with (
            patch("agent.llm.send_within_deadline", side_effect=replies) as send,
            patch("agent.llm.monotonic") as clock,
        ):
            clock.return_value = 1000.0
            self.assertTrue(reasons_by_default(OPENROUTER, "v/m"))
            clock.return_value = 1000.0 + CATALOG_TTL_SECONDS - 1
            self.assertTrue(reasons_by_default(OPENROUTER, "v/m"))
            self.assertEqual(send.call_count, 1)
            clock.return_value = 1000.0 + CATALOG_TTL_SECONDS
            self.assertFalse(reasons_by_default(OPENROUTER, "v/m"))
            self.assertEqual(send.call_count, 2)

    def test_routing_suffixes_use_the_plain_models_answer(self) -> None:
        """``:nitro`` and friends are not listed but reason like the base model."""
        prime_reasoning_catalog({"v/m": True, "v/n": False, "v/m:free": False})
        self.assertTrue(reasons_by_default(OPENROUTER, "v/m:nitro"))
        self.assertTrue(reasons_by_default(OPENROUTER, "v/m:floor"))
        self.assertFalse(reasons_by_default(OPENROUTER, "v/n:nitro"))
        self.assertFalse(reasons_by_default(OPENROUTER, "v/m:free"))
        self.assertFalse(reasons_by_default(OPENROUTER, "v/other:nitro"))
        self.assertFalse(reasons_by_default(OPENROUTER, "v/m:mystery"))

    def test_reasoning_details_are_echoed_back_unchanged(self) -> None:
        """The provider's reasoning blocks reach the next request byte for byte."""
        details = [{"type": "reasoning.encrypted", "data": "abc", "index": 0}]
        message = {"content": "x", "reasoning": "t", "reasoning_details": details}
        with patch("agent.llm.post_within_deadline", return_value=completion(message)):
            reply = self.model.complete([], [])
        self.assertEqual(reply.reasoning["reasoning_details"], details)

    def test_a_cut_off_reply_is_a_token_limit_error(self) -> None:
        """Text that stopped mid-sentence is refused, not returned as complete."""
        cut = truncated({"content": "I am writing to request an extension for"})
        with (
            patch("agent.llm.post_within_deadline", return_value=cut),
            self.assertRaises(ModelError) as caught,
        ):
            self.model.complete([], [])
        self.assertIs(caught.exception.kind, ModelErrorKind.TRUNCATED)
        self.assertIn("cut off", caught.exception.detail)
        self.assertFalse(caught.exception.retryable)

    def test_reasoning_that_used_the_whole_budget_is_a_token_limit_error(self) -> None:
        """A long reasoning-only reply with no content is also a token limit."""
        thinking = truncated({"content": None, "reasoning": "step " * 5000})
        with (
            patch("agent.llm.post_within_deadline", return_value=thinking),
            self.assertRaises(ModelError) as caught,
        ):
            self.model.complete([], [])
        self.assertIs(caught.exception.kind, ModelErrorKind.TRUNCATED)

    def test_a_long_reasoning_reply_that_finished_is_kept(self) -> None:
        """Reasoning is not the problem; only a cut-off answer is."""
        done = completion({"content": "Done.", "reasoning": "step " * 5000})
        with patch("agent.llm.post_within_deadline", return_value=done):
            reply = self.model.complete([], [])
        self.assertEqual(reply.content, "Done.")
