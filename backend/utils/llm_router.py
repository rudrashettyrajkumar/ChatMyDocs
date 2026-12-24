"""The single chokepoint for every LLM call in DocChat (ARCHITECTURE §4).

Agents NEVER import `litellm` directly — they call `complete(role, ...)` or
`stream(role, ...)` here. Each role (`rewriter` / `answerer`) is its own LiteLLM
deployment group, and `FALLBACK_MODEL` is a separate `<role>-fallback` group named
in the Router's `fallbacks`. Do not register both under one name: LiteLLM treats
that as load balancing and sends a share of normal traffic to the fallback. All
model ids come from env via `config.py` (invariant #3).

One global `asyncio.Semaphore(MAX_CONCURRENT_LLM_CALLS)` wraps both public
calls. For `stream()` the slot is held for the WHOLE stream lifetime (released
in the generator's `finally`); a slot freed after mere connection setup would
let dozens of open streams burst a provider's RPM.

Every failover (a non-primary deployment served the call) is logged so free-
tier usage can be reviewed.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

from backend.utils.config import Settings, get_settings

if TYPE_CHECKING:
    from litellm import Router

_log = logging.getLogger("docchat.llm_router")

# Per-role request timeout (seconds). Rewriter sits on the pre-retrieval hot
# path (spec E4 Req 6: rewrite 6s); the answerer streams a long cited reply
# (spec E4 Req 6: first-token 20s, generous because it covers the whole call).
ROLE_TIMEOUTS: dict[str, float] = {
    "rewriter": 6.0,
    "answerer": 20.0,
}

def _key_for(model: str, s: Settings) -> str | None:
    """The provider credential matching a model id's `provider/` prefix.

    Lets a role's env primary migrate to any provider (invariant #3) without
    touching this module: the right key is picked from the id alone. Defaults to
    OpenRouter, the primary gateway.
    """
    if model.startswith("groq/"):
        return s.GROQ_API_KEY
    return s.OPENROUTER_API_KEY


def _dep(name: str, model: str, s: Settings) -> dict[str, Any]:
    """One Router deployment: a group `name` bound to a model + its provider key."""
    params: dict[str, Any] = {"model": model, "api_key": _key_for(model, s)}
    if model.startswith("groq/openai/gpt-oss"):
        # These always reason before answering; "low" keeps the first token quick.
        params["reasoning_effort"] = "low"
    return {"model_name": name, "litellm_params": params}


def _fallback_name(role: str) -> str:
    return f"{role}-fallback"


def _build_model_list(s: Settings) -> list[dict[str, Any]]:
    """Per role: the env primary, and the fallback under its own group name."""
    models: list[dict[str, Any]] = []
    for role in ROLE_TIMEOUTS:
        models.append(_dep(role, _primary_for(role, s), s))
        if _key_for(s.FALLBACK_MODEL, s):
            models.append(_dep(_fallback_name(role), s.FALLBACK_MODEL, s))
    return models


def _build_fallbacks(s: Settings) -> list[dict[str, list[str]]]:
    if not _key_for(s.FALLBACK_MODEL, s):
        return []
    return [{role: [_fallback_name(role)]} for role in ROLE_TIMEOUTS]


_router: Router | None = None
_router_lock = threading.Lock()
_semaphore: asyncio.Semaphore | None = None


def _get_router() -> Router:
    """Build the shared Router singleton once.

    Blocking: importing LiteLLM takes about ten seconds. Call it from a worker
    thread, or the first question freezes every other request.
    """
    global _router
    with _router_lock:
        if _router is None:
            from litellm import Router

            settings = get_settings()
            fallbacks = _build_fallbacks(settings)
            _router = Router(
                model_list=_build_model_list(settings),
                fallbacks=fallbacks,
                # Retrying the failed provider first costs about two seconds of
                # backoff; the fallback can answer immediately.
                num_retries=0 if fallbacks else 1,
            )
        return _router


async def warm_up() -> None:
    """Load LiteLLM at startup, so no visitor waits for it."""
    await asyncio.to_thread(_get_router)


def _get_semaphore() -> asyncio.Semaphore:
    """Lazily build the global concurrency gate (bound to the running loop)."""
    global _semaphore
    if _semaphore is None:
        _semaphore = asyncio.Semaphore(get_settings().MAX_CONCURRENT_LLM_CALLS)
    return _semaphore


def _check_role(role: str) -> float:
    """Return the role's timeout, or fail loudly on an unknown role."""
    try:
        return ROLE_TIMEOUTS[role]
    except KeyError:
        raise ValueError(f"unknown LLM role: {role!r}") from None


def _bare(model_id: str) -> str:
    """Drop the `provider/` prefix so a served model compares to a config id."""
    return model_id.split("/")[-1]


def _primary_for(role: str, s: Settings) -> str:
    """The env-configured primary model id for a role."""
    return {"rewriter": s.REWRITER_MODEL, "answerer": s.ANSWERER_MODEL}[role]


def _log_failover(role: str, served_model: str | None) -> None:
    """Log a structured failover event when a non-primary deployment served."""
    if not served_model:
        return
    primary = _primary_for(role, get_settings())
    # Providers may report a dated variant, e.g. `gemini-3-flash-preview-20251217`.
    if _bare(served_model).startswith(_bare(primary)):
        return
    _log.warning(
        "llm failover",
        extra={
            "event": "llm_failover",
            "role": role,
            "from_provider": primary,
            "to_provider": served_model,
            "reason": "primary unavailable; served by fallback deployment",
        },
    )


def _token_of(chunk: Any) -> str:
    """Best-effort text delta from a streaming chunk ('' if none)."""
    try:
        return chunk.choices[0].delta.content or ""
    except (AttributeError, IndexError, TypeError):
        return ""


async def complete(role: str, messages: list[dict[str, Any]], **kw: Any) -> Any:
    """Non-streaming completion for `role`, through the semaphore + failover chain.

    Returns the raw LiteLLM response (agents read `.choices[0].message.content`).
    Acquiring/releasing the slot is scoped to the single round-trip.
    """
    timeout = _check_role(role)
    async with _get_semaphore():
        router = await asyncio.to_thread(_get_router)
        response = await router.acompletion(
            model=role, messages=messages, timeout=timeout, **kw
        )
    _log_failover(role, getattr(response, "model", None))
    return response


async def stream(role: str, messages: list[dict[str, Any]], **kw: Any) -> AsyncIterator[str]:
    """Stream text tokens for `role`, holding the semaphore for the whole stream.

    The slot is acquired before the call and released in `finally` only after the
    last token — see the module docstring on RPM bursting. Any failure (before or
    mid-stream) propagates to the caller, which degrades it into an SSE error event
    (DocChat has no restart/resume contract, unlike the MyShiva reference).
    """
    timeout = _check_role(role)
    sem = _get_semaphore()
    await sem.acquire()
    served_seen = False
    try:
        router = await asyncio.to_thread(_get_router)
        response = await router.acompletion(
            model=role, messages=messages, stream=True, timeout=timeout, **kw
        )
        async for chunk in response:
            if not served_seen:
                served_seen = True
                _log_failover(role, getattr(chunk, "model", None))
            token = _token_of(chunk)
            if token:
                yield token
    finally:
        sem.release()
