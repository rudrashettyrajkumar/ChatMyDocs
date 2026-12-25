"""Daily cleanup: expired guest accounts (`services/guests.py`), then orphaned uploads
(spec E6 Req 3, ARCHITECTURE §9). The rest of this text is about the orphans.

**Why "orphan", not "24h TTL":** the original spec (pre-auth) wiped every
stored chunk older than 24h — that matched the old anonymous-session design.
The v1.1 auth addendum (`docs/ARCHITECTURE.md` line 4) supersedes that:
documents now persist with the account, no TTL, until the user calls
`DELETE /documents/{doc_id}`. A blanket age sweep would therefore delete every
real user's real documents a day after upload — this script does NOT do that.

What it actually cleans: chunks whose ingestion never got a matching
`dc:doc:{doc_id}` Redis record — the process crashing between the last
`upsert` and `documents.py::_persist_metadata`'s `HSET`, or that `HSET` itself
failing (a real, if rare, possibility: `_persist_metadata` deliberately
swallows Redis errors so a metadata hiccup can't fail the upload, per "errors
degrade, never break"). Those chunks are permanent, invisible, undeletable
garbage under the no-TTL model — nobody can list or delete them, since the
owning doc row never existed. Age is only a grace window (default 1h, comfortably
above any real ingestion) so we never race a run that's still in flight.

Run standalone:
    python -m backend.scripts.cleanup_expired [--dry-run] [--grace-seconds N]
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import time

from backend.services.guests import delete_expired_guests
from backend.utils.redis_client import dc_key, get_redis
from backend.utils.vector_store import get_vector_store

_log = logging.getLogger("docchat.cleanup_expired")

# Ingestion (parse + embed + upsert) finishes in low tens of seconds even for
# MAX_PAGES; 1h leaves a wide margin so a slow-but-live run is never mistaken
# for an orphan.
DEFAULT_GRACE_SECONDS = 3600


async def _orphaned_doc_ids(candidates: set[str]) -> set[str]:
    """A candidate is orphaned iff it has no `dc:doc:{doc_id}` Redis hash —
    i.e. no account ever ended up owning it."""
    redis = get_redis()
    orphans: set[str] = set()
    for doc_id in candidates:
        doc = await redis.hgetall(dc_key("doc", doc_id))
        if not doc:
            orphans.add(doc_id)
    return orphans


async def cleanup_expired(
    *, grace_seconds: int = DEFAULT_GRACE_SECONDS, dry_run: bool = False
) -> int:
    """Delete orphaned (never-persisted) ingestions older than `grace_seconds`.

    Returns the number of orphaned doc_ids found (deleted, unless `dry_run`).
    """
    cutoff = time.time() - grace_seconds
    store = get_vector_store()
    # No session filter, deliberately: this looks for uploads that no account owns.
    candidates = await store.doc_ids_before(cutoff)
    orphans = await _orphaned_doc_ids(candidates)

    if not orphans:
        _log.info("cleanup: no orphaned documents found", extra={"candidates": len(candidates)})
        return 0

    if dry_run:
        _log.info(
            "cleanup: dry-run, would delete %d orphaned doc(s)",
            len(orphans),
            extra={"doc_ids": sorted(orphans)},
        )
        return len(orphans)

    for doc_id in orphans:
        await store.delete_document(doc_id, session_id=None)
    _log.info(
        "cleanup: deleted %d orphaned doc(s)", len(orphans), extra={"doc_ids": sorted(orphans)}
    )
    return len(orphans)


async def _main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run", action="store_true", help="log what would be deleted, delete nothing"
    )
    parser.add_argument(
        "--grace-seconds",
        type=int,
        default=DEFAULT_GRACE_SECONDS,
        help=f"min age before an ingestion is considered (default {DEFAULT_GRACE_SECONDS})",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)
    guests = await delete_expired_guests(dry_run=args.dry_run)
    print(
        f"guests: {guests.guests}, of them expired: {guests.expired} with {guests.documents} "
        f"document(s); deleted: {guests.deleted}, failed: {guests.failed}; "
        f"registered accounts, not touched: {guests.registered}"
    )
    deleted = await cleanup_expired(grace_seconds=args.grace_seconds, dry_run=args.dry_run)
    await get_vector_store().close()
    verb = "would delete" if args.dry_run else "deleted"
    print(f"{verb} {deleted} orphaned document(s)")
    if guests.failed:
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(_main())
