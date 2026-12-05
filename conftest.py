"""Shared pytest fixtures: keep every test offline.

``agent.llm`` asks OpenRouter's public model catalog whether a model reasons by
default before it sends a reasoning cap. Without this fixture any test that
completes a chat turn on OpenRouter would try to reach the network. The catalog
starts out as "fetched, and lists no models", so an unlisted model gets no
reasoning field; tests that care call :func:`agent.llm.prime_reasoning_catalog`.
"""

from collections.abc import Iterator

import pytest

from agent import llm


@pytest.fixture(autouse=True)
def _offline_reasoning_catalog() -> Iterator[None]:
    """Give each test an empty, already-fetched catalog and restore it after."""
    llm.prime_reasoning_catalog({})
    yield
    llm.prime_reasoning_catalog(None)
