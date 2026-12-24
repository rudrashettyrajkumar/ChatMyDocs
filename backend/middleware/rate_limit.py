"""Request quotas and limits (ARCHITECTURE §7).

* **Documents per account**: the size of the `dc:session:{sid}:docs` set plus
  uploads still running, so parallel uploads cannot pass the check together.
* **Uploads per IP per day**: accounts are free to create, so a per-account quota
  alone would not protect the server.
* **Questions per account per day**: counted before any LLM call. Counting after
  the answer let parallel requests all pass the check.
* **Demo mode**: calls of all visitors together per UTC day, and questions and uploads per
  IP per day. The free limits of the provider accounts are shared by everyone.
* **Sign-in and registration**: per IP, and per email for sign-in.

If Redis is unreachable, counters fall back to this process's memory: errors
degrade, and the limits stay in force. The container runs one worker.
"""

from __future__ import annotations

import hashlib
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Literal

from fastapi import HTTPException, Request, status

from backend.ingestion.errors import IngestValidationError
from backend.utils.ai import AIError
from backend.utils.client_ip import client_ip
from backend.utils.config import get_settings
from backend.utils.redis_client import dc_key, get_redis

_log = logging.getLogger("docchat.rate_limit")
_DAY_S = 24 * 3600


class QuestionLimitExceeded(Exception):
    """The account has already asked `MAX_QUESTIONS_PER_DAY` questions today."""


# In-process counters, used only while Redis is unreachable: {key: (count, expires)}.
_local_counts: dict[str, tuple[int, float]] = {}
_MAX_LOCAL_KEYS = 10_000


def _hit_locally(key: str, window_s: int) -> int:
    now = time.monotonic()
    if len(_local_counts) >= _MAX_LOCAL_KEYS:
        for stale in [k for k, (_, expires) in _local_counts.items() if expires <= now]:
            del _local_counts[stale]
        if len(_local_counts) >= _MAX_LOCAL_KEYS:
            _local_counts.clear()
    count, expires = _local_counts.get(key, (0, 0.0))
    if expires <= now:
        count, expires = 0, now + window_s
    _local_counts[key] = (count + 1, expires)
    return count + 1


async def _hit(key: str, window_s: int) -> int:
    """Count one request in a fixed window and return the running total.

    These limits protect sign-in and the shared free models, so a Redis outage
    falls back to per-process counting instead of "no limit". INCR and EXPIRE go
    in one round trip: a counter left without a TTL would block a caller forever.
    """
    try:
        count, _ = await get_redis().pipeline(("INCR", key), ("EXPIRE", key, window_s, "NX"))
        return int(count)
    except Exception as exc:  # noqa: BLE001 — any Redis failure means "count here instead"
        _log.warning("rate limit store unavailable; counting locally", extra={"error": str(exc)})
        return _hit_locally(key, window_s)


async def _enforce(key: str, *, limit: int, window_s: int) -> None:
    if await _hit(key, window_s) > limit:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many attempts. Please wait a while and try again.",
            headers={"Retry-After": str(window_s)},
        )


def limit_per_ip(scope: str, setting: str, window_s: int) -> Callable[[Request], Awaitable[None]]:
    """A route dependency: at most `Settings.<setting>` requests per IP per window."""

    async def dependency(request: Request) -> None:
        await _enforce(
            dc_key("rl", scope, "ip", client_ip(request)),
            limit=getattr(get_settings(), setting),
            window_s=window_s,
        )

    return dependency


async def check_login_email(email: str) -> None:
    """Limit sign-in attempts against one account, whatever address they come from."""
    digest = hashlib.sha256(email.encode()).hexdigest()[:32]  # keep the address out of Redis
    await _enforce(
        dc_key("rl", "login", "email", digest),
        limit=get_settings().RATE_LOGIN_PER_EMAIL_HOUR,
        window_s=3600,
    )


# Uploads in progress: {session_id: {upload_id: started}}. An entry expires, in
# case a client disconnects before its stream starts and nothing releases it.
_uploads: dict[str, dict[str, float]] = {}
_UPLOAD_MAX_S = 600


def release_upload(session_id: str, upload_id: str) -> None:
    running = _uploads.get(session_id, {})
    running.pop(upload_id, None)
    if not running:
        _uploads.pop(session_id, None)


async def reserve_upload(session_id: str, upload_id: str) -> None:
    """Take one of the account's `MAX_DOCS_PER_SESSION` slots, or reject.

    The caller must `release_upload` when ingestion ends.
    """
    limit = get_settings().MAX_DOCS_PER_SESSION
    now = time.monotonic()
    running = _uploads.setdefault(session_id, {})
    for stale in [k for k, started in running.items() if now - started > _UPLOAD_MAX_S]:
        del running[stale]
    running[upload_id] = now  # before the await, so parallel uploads see each other
    try:
        stored = len(await get_redis().smembers(dc_key("session", session_id, "docs")))
    except Exception as exc:  # noqa: BLE001 — Redis outage must not break uploads
        _log.warning("document count check failed; allowing upload", extra={"error": str(exc)})
        stored = 0
    if stored + len(running) > limit:
        release_upload(session_id, upload_id)
        raise IngestValidationError(
            "too_many_documents",
            f"You can keep {limit} documents at a time. Delete one first.",
            status_code=400,
        )


async def check_and_increment_ip_upload(caller_ip: str) -> None:
    """Count one upload for this IP; reject once it exceeds the daily cap."""
    count = await _hit(dc_key("iplimit", caller_ip), _DAY_S)
    if count > get_settings().MAX_UPLOADS_PER_IP_DAY:
        raise IngestValidationError(
            "upload_limit_exceeded",
            "Upload limit reached for today. Please try again tomorrow.",
            status_code=429,
        )


async def consume_question(session_id: str) -> None:
    """Count one question; raise once the account is over its daily quota."""
    settings = get_settings()
    count = await _hit(dc_key("qcount", session_id), settings.SESSION_TTL_HOURS * 3600)
    if count > settings.MAX_QUESTIONS_PER_DAY:
        raise QuestionLimitExceeded(
            f"Daily question limit reached ({settings.MAX_QUESTIONS_PER_DAY}/day). "
            "Please try again tomorrow."
        )


_INSTEAD = "Add your own OpenRouter key to continue, or look at the prepared sample."


async def take_demo_call(kind: Literal["chat", "embed"]) -> None:
    """Count one call to a free model, before it is made, against today's total."""
    settings = get_settings()
    limit = settings.DEMO_CHAT_DAILY if kind == "chat" else settings.DEMO_EMBED_DAILY
    day = time.strftime("%Y%m%d", time.gmtime())
    if await _hit(dc_key("demo", day, kind), _DAY_S) > limit:
        raise AIError("demo_limit", f"The free demo has reached its limit for today. {_INSTEAD}")


async def check_demo_visitor(kind: Literal["question", "upload"], caller_ip: str) -> None:
    """Count one demo question or upload of this address."""
    settings = get_settings()
    question = kind == "question"
    limit = settings.DEMO_QUESTIONS_PER_IP_DAY if question else settings.DEMO_UPLOADS_PER_IP_DAY
    if await _hit(dc_key("demo", kind, "ip", caller_ip), _DAY_S) > limit:
        raise AIError(
            "demo_limit", f"That was the last free demo {kind} for today ({limit}). {_INSTEAD}"
        )
