"""Roles and the shared concurrency limit. What OpenRouter's replies and failures turn
into is tested over real HTTP in `integration/`."""

import asyncio

import pytest

from backend.tests.conftest import AI
from backend.utils import llm_router
from backend.utils.ai import AIError
from backend.utils.config import get_settings


async def test_unknown_role_raises():
    with pytest.raises(ValueError, match="unknown LLM role"):
        await llm_router.complete("nonexistent", [], AI)


async def test_every_call_goes_through_the_counted_chokepoint(assert_no_llm_calls):
    """Proves the guard that other tests rely on can see a call."""
    with pytest.raises(AIError):
        await llm_router.complete("rewriter", [], AI)
    with pytest.raises(AIError):
        [t async for t in llm_router.stream("answerer", [], AI)]
    assert assert_no_llm_calls.call_count == 2


async def test_a_stream_holds_its_slot_until_it_ends(monkeypatch):
    monkeypatch.setenv("MAX_CONCURRENT_LLM_CALLS", "1")
    get_settings.cache_clear()
    monkeypatch.setattr(llm_router, "_semaphore", None)
    slot = llm_router._get_semaphore()
    async with slot:
        waiting = asyncio.ensure_future(llm_router.complete("rewriter", [], AI))
        await asyncio.sleep(0.05)
        assert not waiting.done()
        waiting.cancel()
