"""Idempotent setup of the vector store (spec E2 Req 5, ARCHITECTURE §5.1): the Qdrant
collection and its payload indexes, or the pgvector table.

Run standalone (`python -m backend.scripts.create_collection`) or awaited from
`main.py`'s startup lifespan (spec Req 5: "called on startup too").
"""

from __future__ import annotations

import asyncio
import logging

from backend.utils.vector_store import get_vector_store


async def ensure_collection() -> None:
    await get_vector_store().ensure()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(ensure_collection())
