"""The fixed allowlist of model providers, and how one is chosen.

Both the chat agent (``agent.llm``) and the scheduling baseline
(``evaluation.scheduling``) talk to OpenAI-compatible chat-completions
endpoints. Everything that differs between providers lives in one
:class:`Provider`: the endpoint, the environment variable holding its key, the
default model, request headers and extra request fields.

Endpoints are constants in this file. No URL is ever read from the
environment, a command-line flag, a request header or other user input, so a
hostile setting cannot point the server's outbound requests at an internal
address (SSRF). Callers
choose a provider by *name*, and an unknown name raises
:class:`UnknownProviderError` instead of falling back to anything.
"""

import argparse
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

PROVIDER_ENV = "DEADLINE_AGENT_PROVIDER"
DEFAULT_PROVIDER = "openrouter"
# An environment variable name: letters, digits and underscores only. The
# evaluation CLIs accept one to pick a numbered key (``GEMINI_API_KEY_3``); the
# pattern keeps a pasted key or path from being treated, and echoed, as a name.
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
# One cheap authenticated GET per provider, used to test a student's key.
# OpenRouter's model list is public, so its key-information endpoint is used.
OPENROUTER_CHECK_URL = "https://openrouter.ai/api/v1/key"
GEMINI_CHECK_URL = "https://generativelanguage.googleapis.com/v1beta/openai/models"
# OpenRouter's public model catalog (no key needed). Each entry's ``reasoning``
# object says whether the model reasons by default.
OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"


class UnknownProviderError(ValueError):
    """A provider name that is not in the allowlist."""


@dataclass(frozen=True)
class Provider:
    """One OpenAI-compatible chat-completions provider.

    ``extra_body`` fields are added to every request unless the caller already
    set that field. ``default_model`` is used when no model is configured.
    ``check_url`` answers an authenticated GET cheaply (no tokens are spent),
    so a key can be tested without a chat turn. ``models_url`` is a public
    catalog saying which models reason by default; a provider without one
    (Gemini) is never sent a separate reasoning cap.
    """

    name: str
    label: str
    url: str
    check_url: str
    key_env: str
    default_model: str | None = None
    extra_body: Mapping[str, Any] = field(default_factory=dict)
    models_url: str | None = None

    def request_headers(self, api_key: str) -> dict[str, str]:
        """Return the request headers; both providers use a Bearer key."""
        return {"Authorization": f"Bearer {api_key}"}

    def request_body(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Return ``payload`` plus this provider's extra fields (payload wins)."""
        return {**self.extra_body, **payload}


OPENROUTER = Provider(
    name="openrouter",
    label="OpenRouter",
    url=OPENROUTER_URL,
    check_url=OPENROUTER_CHECK_URL,
    key_env="OPENROUTER_API_KEY",
    models_url=OPENROUTER_MODELS_URL,
)
# Google AI Studio's OpenAI-compatible endpoint. Gemini 3 also needs the
# ``extra_content`` on tool calls sent back; see ``agent.llm.ToolCall``.
GEMINI = Provider(
    name="gemini",
    label="Gemini",
    url=GEMINI_URL,
    check_url=GEMINI_CHECK_URL,
    key_env="GEMINI_API_KEY",
    default_model="gemini-3-flash-preview",
)
PROVIDERS: Mapping[str, Provider] = MappingProxyType(
    {provider.name: provider for provider in (OPENROUTER, GEMINI)}
)


def provider_named(name: str) -> Provider:
    """Look up a provider by name (case-insensitive) or raise."""
    provider = PROVIDERS.get(name.strip().lower())
    if provider is None:
        raise UnknownProviderError(
            f"Unknown provider; choose one of: {', '.join(sorted(PROVIDERS))}."
        )
    return provider


def selected_provider(
    environ: Mapping[str, str], override: str | None = None
) -> Provider:
    """Pick the provider: ``override``, then the environment, then the default."""
    name = override or environ.get(PROVIDER_ENV, "").strip() or DEFAULT_PROVIDER
    return provider_named(name)


def api_key_for(
    provider: Provider, environ: Mapping[str, str], key_env: str | None = None
) -> str:
    """Return the stripped API key from ``key_env`` (default: the provider's)."""
    return environ.get(key_env or provider.key_env, "").strip()


def _env_name(value: str) -> str:
    """Accept only a plain variable name for ``--api-key-env``."""
    if not ENV_NAME.fullmatch(value):
        # Never echo the value: a mistaken argument may be the key itself.
        raise argparse.ArgumentTypeError(
            "expected the NAME of an environment variable, not its value"
        )
    return value


def add_provider_arguments(parser: argparse.ArgumentParser) -> None:
    """Add the shared ``--provider`` and ``--api-key-env`` evaluation flags."""
    parser.add_argument(
        "--provider",
        choices=sorted(PROVIDERS),
        help=f"Model provider (default: ${PROVIDER_ENV}, else {DEFAULT_PROVIDER})",
    )
    parser.add_argument(
        "--api-key-env",
        type=_env_name,
        metavar="NAME",
        help="Name of the environment variable holding the API key "
        "(default: the provider's, e.g. GEMINI_API_KEY_3 picks a numbered key). "
        "Only the name is used; the key is never recorded.",
    )
