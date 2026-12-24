"""The single chokepoint for every chat model call.

Agents call `complete(role, ...)` or `stream(role, ...)`; nothing else talks to a chat
model. `AI` (see `ai.py`) says which models to use and whose key pays. In demo mode the
targets are tried in order: a free model that is down or at its limit is replaced by the
next one, as long as no text has reached the visitor. An own key has one target.

The providers' OpenAI-compatible API is called directly over HTTP. LiteLLM, used before,
puts each call's parameters, the key included, into its logging queue, and importing it
took about a minute on a free server.

One global `asyncio.Semaphore(MAX_CONCURRENT_LLM_CALLS)` wraps every request. For
`stream()` the slot is held for the WHOLE stream, which bounds the number of answers this
small server handles at once.

Every failure becomes an `AIError` without a chained cause, so no traceback can show the
request.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import Any

import httpx

from backend.middleware.rate_limit import take_demo_call
from backend.utils.ai import AI, BASE_URLS, AIError, Target
from backend.utils.config import get_settings

_log = logging.getLogger("docchat.llm_router")

# Seconds. The rewriter sits before retrieval, so it must be quick. For the answerer,
# "first" is the wait for the next piece of the stream and "total" bounds all of it.
ROLE_TIMEOUTS: dict[str, tuple[float, float]] = {
    "rewriter": (12.0, 12.0),
    "answerer": (30.0, 120.0),
}

_semaphore: asyncio.Semaphore | None = None


def _get_semaphore() -> asyncio.Semaphore:
    """Lazily build the global concurrency gate (bound to the running loop)."""
    global _semaphore
    if _semaphore is None:
        _semaphore = asyncio.Semaphore(get_settings().MAX_CONCURRENT_LLM_CALLS)
    return _semaphore


class _Failed(Exception):
    """One target failed; `status` is all that is kept of the reason."""

    def __init__(self, status: int | None) -> None:
        super().__init__(status)
        self.status = status


def _body_error(body: Any) -> int | None:
    """The status inside a 200 reply: OpenRouter reports some failures that way."""
    code = body["error"].get("code") if isinstance(body.get("error"), dict) else None
    return code if isinstance(code, int) else None


async def _post(
    role: str, target: Target, messages: list[dict[str, Any]], options: dict[str, Any]
) -> AsyncIterator[str]:
    """One request; yields the raw lines of the reply. Raises only `_Failed`."""
    wait, total = ROLE_TIMEOUTS[role]
    target.check()
    payload = {"model": target.model, "messages": messages, **target.options, **options}
    url = f"{BASE_URLS[target.provider]}/chat/completions"
    status: int | None = None
    async with _get_semaphore():
        # Not asyncio.timeout: the heartbeat reads each piece of a stream in a new task.
        deadline = time.monotonic() + total
        try:
            async with (
                httpx.AsyncClient(timeout=httpx.Timeout(wait, connect=10.0)) as http,
                http.stream("POST", url, headers=target.headers, json=payload) as response,
            ):
                if response.status_code == 200:
                    async for line in response.aiter_lines():
                        if time.monotonic() > deadline:
                            raise TimeoutError
                        yield line
                    return
                status = response.status_code
        except (httpx.HTTPError, TimeoutError):
            pass
    raise _Failed(status)


async def _tokens(lines: AsyncIterator[str]) -> AsyncIterator[str]:
    """The text pieces of an event stream. One without any text is a failure too."""
    empty = True
    async for line in lines:
        data = line.removeprefix("data:").strip()
        if not line.startswith("data:") or data == "[DONE]":
            continue  # blank lines, and the ": OPENROUTER PROCESSING" comments
        try:
            chunk = json.loads(data)
            failed = "error" in chunk
            status = _body_error(chunk) if failed else None
            choices = chunk.get("choices") or [{}]
            token = "" if failed else (choices[0].get("delta") or {}).get("content") or ""
        except (ValueError, KeyError, TypeError, AttributeError):
            failed, status, token = True, None, ""
        if failed:
            raise _Failed(status)
        if token:
            empty = False
            yield token
    if empty:
        raise _Failed(None)


def _text(raw: str) -> str:
    """The text of a reply that was not streamed."""
    try:
        body = json.loads(raw)
        if "error" not in body:
            return body["choices"][0]["message"]["content"] or ""
        status = _body_error(body)
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        status = None
    raise _Failed(status)


async def _start(role: str, ai: AI) -> tuple[Target, ...]:
    if role not in ROLE_TIMEOUTS:
        raise ValueError(f"unknown LLM role: {role!r}")
    if ai.demo:
        await take_demo_call("chat")
    return ai.chat(role)


def _note(role: str, target: Target, ai: AI, status: int | None) -> AIError:
    error = ai.error(status, target.model)
    _log.warning(
        "llm call failed: role=%s model=%s/%s status=%s code=%s",
        role, target.provider, target.model, status, error.code,
    )  # fmt: skip
    return error


async def complete(role: str, messages: list[dict[str, Any]], ai: AI, **options: Any) -> str:
    """The reply text of one call."""
    error: AIError | None = None
    for target in await _start(role, ai):
        try:
            async with aclosing(_post(role, target, messages, options)) as lines:
                return _text("\n".join([line async for line in lines]))
        except _Failed as exc:
            error = _note(role, target, ai, exc.status)
    assert error is not None
    raise error


async def stream(
    role: str, messages: list[dict[str, Any]], ai: AI, **options: Any
) -> AsyncIterator[str]:
    """The reply as text pieces. Once a piece is out, there is no switch to another
    model: the visitor would read two half answers."""
    error: AIError | None = None
    for target in await _start(role, ai):
        started = False
        try:
            async with aclosing(
                _post(role, target, messages, {**options, "stream": True})
            ) as lines:
                async for token in _tokens(lines):
                    started = True
                    yield token
            return
        except _Failed as exc:
            error = _note(role, target, ai, exc.status)
        if started:
            break
    assert error is not None
    raise error
