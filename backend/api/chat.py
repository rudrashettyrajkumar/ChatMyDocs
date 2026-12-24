"""`POST /chat/stream` (spec E4 deliverables, ARCHITECTURE §3.2/§7).

The question-limit check is the one synchronous pre-flight rejection (spec Req
5: "before any LLM call") — same validation-before-streaming split as
`documents.py`: everything after it commits to `text/event-stream`, so any
later failure surfaces only as a terminal SSE `error` event, never an HTTP
error code.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from backend.api.deps import get_tenant_id
from backend.middleware.rate_limit import (
    QuestionLimitExceeded,
    check_demo_visitor,
    consume_question,
)
from backend.pipeline.chat_pipeline import run_chat_pipeline
from backend.services.history import load_turns
from backend.utils.ai import AI, request_ai
from backend.utils.client_ip import client_ip
from backend.utils.guardrails import check_input
from backend.utils.redis_client import dc_key, get_redis
from backend.utils.text import CleanText

router = APIRouter()
_log = logging.getLogger("docchat.api.chat")


class ChatRequest(BaseModel):
    question: CleanText = Field(min_length=1, max_length=4000)


async def _documents(session_id: str) -> list[dict[str, str]]:
    """The session's document records, for the no-docs check, the rewriter's context
    and the embedding models to search with.

    Best-effort: a Redis outage degrades to an empty list, which routes the
    turn into the (harmless, if wrong) no-docs canned reply rather than a 500.
    """
    redis = get_redis()
    try:
        doc_ids = await redis.smembers(dc_key("session", session_id, "docs"))
        docs = [await redis.hgetall(dc_key("doc", doc_id)) for doc_id in doc_ids]
        return [doc for doc in docs if doc.get("filename")]
    except Exception as exc:  # noqa: BLE001 — a Redis outage must not break chat
        _log.warning("failed to load document list; degrading to empty", extra={"error": str(exc)})
        return []


@router.post("/chat/stream", response_model=None)
async def chat_stream(
    body: ChatRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    session_id: str = Depends(get_tenant_id),
    ai: AI = Depends(request_ai),
) -> StreamingResponse | JSONResponse:
    try:
        await consume_question(session_id)
    except QuestionLimitExceeded as exc:
        return JSONResponse(
            status_code=429, content={"error": "rate_limited", "detail": str(exc)}
        )

    documents = await _documents(session_id)
    # Canned replies (no documents, blocked message) use no model, so they do not count.
    if ai.demo and documents and check_input(body.question) is None:
        await check_demo_visitor("question", client_ip(request))
    history_turns = await load_turns(session_id)

    return StreamingResponse(
        run_chat_pipeline(
            question=body.question,
            session_id=session_id,
            history_turns=history_turns,
            filenames=[doc["filename"] for doc in documents],
            embed_models={doc["embed_model"] for doc in documents if doc.get("embed_model")},
            ai=ai,
            background_tasks=background_tasks,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
