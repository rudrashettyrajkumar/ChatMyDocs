"""Retrieval agent — multi-query embed + session-filtered search + RRF fusion.

ARCHITECTURE §3.2 step 4 / §5.3-5.4, spec E3 Req 2-5. Takes the rewrite
agent's standalone queries, embeds all of them in ONE batched call, runs a
session-filtered search per query in parallel, fuses the ranked lists
with `utils.rrf.reciprocal_rank_fusion`, and returns the top 6 chunks
numbered and labeled for citation.

The `session_id` payload filter is built in exactly ONE place in this module
(`_search_one`) — call sites never construct their own filter (qdrant-rag
skill / CLAUDE.md invariant 2, ARCHITECTURE §5.1). A test asserts the filter
is present on every search call.

Errors degrade (spec Req 5): a single query's SEARCH failing degrades to proceeding
with whichever queries succeeded; every search failing degrades to empty chunks +
low_relevance. A failing embed call is raised, because the visitor has to know that
their key or model did not work.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection
from dataclasses import dataclass

from backend.utils.ai import AI
from backend.utils.config import get_settings
from backend.utils.embeddings import embed
from backend.utils.rrf import reciprocal_rank_fusion
from backend.utils.vector_store import Hit, get_vector_store

_log = logging.getLogger("docchat.retrieval_agent")

# Per-query candidate pool before fusion (ARCHITECTURE §5.3: "top-8 per query").
_SEARCH_LIMIT_PER_QUERY = 8


@dataclass(frozen=True)
class RetrievedChunk:
    """One fused, citation-numbered chunk (spec Req 3)."""

    n: int  # 1-based citation number, stable across the fused ranking
    id: str
    doc_id: str
    filename: str
    page_start: int
    page_end: int
    text: str
    score: float
    citation_label: str


@dataclass(frozen=True)
class RetrievalResult:
    chunks: list[RetrievedChunk]
    low_relevance: bool


# Shared degraded-path result (spec Req 5: never an exception out of the agent).
_EMPTY_RESULT = RetrievalResult(chunks=[], low_relevance=True)


def _citation_label(filename: str, page_start: int, page_end: int) -> str:
    """`"{filename}, p.{page_start}"`, or a `p.{start}-{end}` range when the
    chunk spans pages (spec Req 3)."""
    if page_start == page_end:
        return f"{filename}, p.{page_start}"
    return f"{filename}, p.{page_start}–{page_end}"


async def _search_all(
    vectors: list[tuple[str, list[float]]], session_id: str
) -> list[list[Hit]]:
    """Run one filtered search per (embedding model, query vector) in parallel.

    A failing search is logged and dropped, not propagated (spec Req 5:
    partial failure degrades to whatever succeeded).
    """
    store = get_vector_store()
    results = await asyncio.gather(
        *(
            store.search(
                vector, session_id=session_id, embed_model=model, limit=_SEARCH_LIMIT_PER_QUERY
            )
            for model, vector in vectors
        ),
        return_exceptions=True,
    )
    lists: list[list[Hit]] = []
    for result in results:
        if isinstance(result, Exception):
            _log.warning("vector search failed; degrading", extra={"error": str(result)})
            continue
        lists.append(result)
    return lists


def _to_chunk(point: Hit, n: int) -> RetrievedChunk:
    payload = point.payload
    filename = payload.get("filename", "")
    page_start = payload.get("page_start", 0)
    page_end = payload.get("page_end", 0)
    return RetrievedChunk(
        n=n,
        id=point.id,
        doc_id=payload.get("doc_id", ""),
        filename=filename,
        page_start=page_start,
        page_end=page_end,
        text=payload.get("text", ""),
        score=point.score,
        citation_label=_citation_label(filename, page_start, page_end),
    )


async def retrieve(
    queries: list[str], session_id: str, ai: AI, embed_models: Collection[str]
) -> RetrievalResult:
    """Embed `queries`, search filtered to `session_id`, fuse, and label.

    `embed_models` are the models the account's documents were embedded with. Each needs
    its own query vectors; rank fusion then merges the lists, whose scores are not
    comparable.

    Raises `AIError` when embedding fails: answering "not in your documents" would be
    untrue. A failing search degrades to `RetrievalResult([], low_relevance=True)`.
    """
    if not queries:
        return _EMPTY_RESULT

    settings = get_settings()
    vectors = [
        (model, vector)
        for model in sorted(embed_models)
        for vector in await embed(queries, ai, model)
    ]

    result_lists = await _search_all(vectors, session_id)
    if not result_lists:
        return _EMPTY_RESULT

    fused = reciprocal_rank_fusion(result_lists)
    if not fused:
        return _EMPTY_RESULT

    best_score = max(point.score for point in fused)
    low_relevance = best_score < settings.RELEVANCE_THRESHOLD

    chunks = [_to_chunk(point, n) for n, point in enumerate(fused, start=1)]
    return RetrievalResult(chunks=chunks, low_relevance=low_relevance)
