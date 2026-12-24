"""LLM router: model list construction, semaphore cap, failover chain shape."""

import pytest

from backend.utils.config import Settings
from backend.utils.llm_router import (
    ROLE_TIMEOUTS,
    _build_fallbacks,
    _build_model_list,
    _check_role,
    _key_for,
)


def _groups(s: Settings) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {}
    for dep in _build_model_list(s):
        groups.setdefault(dep["model_name"], []).append(dep["litellm_params"]["model"])
    return groups


def test_primary_and_fallback_are_separate_groups():
    """One shared group would mean load balancing, not failover."""
    s = Settings(OPENROUTER_API_KEY="or-key", GROQ_API_KEY="groq-key")
    assert _groups(s) == {
        "rewriter": [s.REWRITER_MODEL],
        "rewriter-fallback": [s.FALLBACK_MODEL],
        "answerer": [s.ANSWERER_MODEL],
        "answerer-fallback": [s.FALLBACK_MODEL],
    }
    assert _build_fallbacks(s) == [
        {"rewriter": ["rewriter-fallback"]},
        {"answerer": ["answerer-fallback"]},
    ]


def test_no_fallback_without_its_provider_key():
    s = Settings(OPENROUTER_API_KEY="or-key", GROQ_API_KEY=None)
    assert set(_groups(s)) == {"rewriter", "answerer"}
    assert _build_fallbacks(s) == []


def test_key_for_picks_provider_credential():
    s = Settings(OPENROUTER_API_KEY="or-key", GROQ_API_KEY="groq-key")
    assert _key_for("groq/openai/gpt-oss-120b", s) == "groq-key"
    assert _key_for("openrouter/google/gemini-3-flash-preview", s) == "or-key"


def test_unknown_role_raises():
    with pytest.raises(ValueError, match="unknown LLM role"):
        _check_role("nonexistent")


def test_role_timeouts_defined_for_both_roles():
    assert set(ROLE_TIMEOUTS) == {"rewriter", "answerer"}
    assert ROLE_TIMEOUTS["rewriter"] > 0
    assert ROLE_TIMEOUTS["answerer"] > 0


async def test_complete_goes_through_router(assert_no_llm_calls):
    """Sanity: complete() actually hits the Router (guard counts > 0), proving
    no direct litellm bypass exists in this module."""
    import backend.utils.llm_router as llm_router

    llm_router._router = None
    llm_router._semaphore = None

    await llm_router.complete("rewriter", [{"role": "user", "content": "hi"}])
    assert assert_no_llm_calls.call_count == 1
