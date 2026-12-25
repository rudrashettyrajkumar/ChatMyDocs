"""Guest accounts end after `GUEST_TTL_HOURS`, counted from their creation.

"Try it with a sample document" on the website registers `guest-<uuid>@demo.local`. The
address is all that marks a guest: nobody else gets one like it, and the app has no way to
turn a guest into a registered account (signing up creates a new one). The last use of an
account is not stored, so age counts from creation.

Two parts belong together. The token of a guest stops working after the time limit
(`middleware/jwt_auth.py`), and `delete_expired_guests` removes the account an hour later.
Without the first, an open browser tab could still upload files that nobody owns.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass

from backend.utils.config import get_settings
from backend.utils.redis_client import dc_key, get_redis
from backend.utils.vector_store import get_vector_store

_log = logging.getLogger("docchat.guests")

_GUEST_EMAIL = re.compile(r"guest-[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}@demo\.local")
# An upload that started just before the token ended must be finished before the deletion.
_GRACE_S = 3600


@dataclass
class GuestSweep:
    """Counts only: nothing here names an account."""

    guests: int = 0  # all guest accounts
    expired: int = 0  # of them, over the time limit
    documents: int = 0  # recorded documents of the expired ones
    deleted: int = 0
    failed: int = 0
    registered: int = 0  # never touched


def is_guest(email: str) -> bool:
    return _GUEST_EMAIL.fullmatch(email) is not None


def guest_expired(started: float) -> bool:
    return time.time() - started > get_settings().GUEST_TTL_HOURS * 3600


async def delete_expired_guests(*, dry_run: bool = False) -> GuestSweep:
    """Delete expired guests one by one with everything they own.

    Safe to repeat, to interrupt and to run twice at once: every step deletes by the
    guest's own id, and the account record, which leads to the rest, goes last.
    """
    redis = get_redis()
    prefix = dc_key("user", "")
    result = GuestSweep()
    seen: set[str] = set()  # SCAN may return a key more than once
    cursor = "0"
    while True:
        cursor, keys = await redis.scan(cursor, match=f"{prefix}*")
        for key in set(keys) - seen:
            seen.add(key)
            if not is_guest(key.removeprefix(prefix)):
                result.registered += 1
                continue
            result.guests += 1
            try:
                await _sweep_guest(key, result, dry_run=dry_run)
            except Exception as exc:  # noqa: BLE001 — the next run tries this one again
                result.failed += 1
                _log.warning("a guest could not be deleted: %r", exc)
        if cursor == "0":
            break
    _log.info("guest sweep%s: %s", " (dry run)" if dry_run else "", result)
    return result


async def _sweep_guest(key: str, result: GuestSweep, *, dry_run: bool) -> None:
    redis = get_redis()
    account = await redis.hgetall(key)
    user_id, created = account.get("id"), account.get("created_at")
    # Incomplete: being registered right now, or just deleted by another run. A different
    # address in the record would mean that somebody made this account their own.
    if not user_id or not created or account.get("email") != key.removeprefix(dc_key("user", "")):
        return
    if not guest_expired(float(created) + _GRACE_S):
        return
    result.expired += 1

    docs_key = dc_key("session", user_id, "docs")
    doc_keys = [dc_key("doc", doc_id) for doc_id in await redis.smembers(docs_key)]
    result.documents += len(doc_keys)
    if dry_run:
        return
    await get_vector_store().delete_session(user_id)
    owned = [
        *doc_keys,
        docs_key,
        dc_key("history", user_id),
        dc_key("qcount", user_id),
        dc_key("userid", user_id),
    ]
    await redis.pipeline(*(("DEL", owned_key) for owned_key in owned))
    await redis.delete(key)
    result.deleted += 1
