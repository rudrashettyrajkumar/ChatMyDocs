"""Batched embedding through OpenRouter, shared by ingestion and retrieval.

A document and the questions about it must use the SAME model: vectors of two models are
not comparable. So the model is an argument, ingestion stores it with every chunk, and
retrieval embeds each question once per model that the account's documents use.

OpenRouter gotcha: a 200 can still carry an `{"error": ...}` body.

Batched at `EMBED_BATCH_SIZE` (config, default 100) texts per request.
"""

from __future__ import annotations

import logging

import httpx

from backend.middleware.rate_limit import take_demo_call
from backend.utils.ai import AI, BASE_URLS, AIError, Target
from backend.utils.config import get_settings

_log = logging.getLogger("docchat.embeddings")

EMBED_DIM = 768
EMBED_TIMEOUT_S = 30.0  # free models can be slow with a full batch


async def _embed_batch(texts: list[str], target: Target, ai: AI) -> list[list[float]]:
    """One `/embeddings` call for a single batch, order-preserving."""
    target.check()
    if ai.demo:
        await take_demo_call("embed")
    status: int | None = None
    try:
        async with httpx.AsyncClient(timeout=EMBED_TIMEOUT_S) as http:
            resp = await http.post(
                f"{BASE_URLS[target.provider]}/embeddings",
                headers=target.headers,
                json={"model": target.model, "input": texts, "dimensions": EMBED_DIM},
            )
        status = resp.status_code
        if status == 200:
            body = resp.json()
            if rows := body.get("data"):
                rows = sorted(rows, key=lambda row: row.get("index", 0))
                vectors = [row["embedding"] for row in rows]
                if len(vectors) == len(texts) and all(len(v) == EMBED_DIM for v in vectors):
                    return vectors
            code = (body.get("error") or {}).get("code")
            status = code if isinstance(code, int) else None
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        status = None
    error: AIError = ai.error(status, target.model)
    _log.warning("embedding failed: %s status=%s code=%s", target.model, status, error.code)
    raise error


async def embed(texts: list[str], ai: AI, model: str | None = None) -> list[list[float]]:
    """Embed `texts` into 768-dim vectors, in order. `model` defaults to the one for new
    uploads. Raises `AIError` on any failure."""
    target = ai.embedder(model or ai.embed_model)
    size = get_settings().EMBED_BATCH_SIZE
    vectors: list[list[float]] = []
    for start in range(0, len(texts), size):
        vectors += await _embed_batch(texts[start : start + size], target, ai)
    return vectors
