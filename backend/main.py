"""FastAPI app factory. Entrypoint: `uvicorn backend.main:app`."""

import asyncio
import logging
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from backend.api import auth, chat, documents, health
from backend.middleware.body_limit import BodyLimitMiddleware
from backend.scripts.create_collection import ensure_collection
from backend.services.guests import delete_expired_guests
from backend.utils import embeddings, redis_client
from backend.utils.ai import AIError
from backend.utils.config import get_settings
from backend.utils.vector_store import get_vector_store

logging.basicConfig(level=logging.INFO)
_log = logging.getLogger("docchat.app")

# After the start-up rush, then again while the server stays awake. The daily GitHub job
# (`cleanup.yml`) covers the time when it sleeps.
_FIRST_SWEEP_S = 120
_SWEEP_EVERY_S = 6 * 3600


async def _sweep_guests() -> None:
    await asyncio.sleep(_FIRST_SWEEP_S)
    while True:
        try:
            await delete_expired_guests()
        except Exception as exc:  # noqa: BLE001 — housekeeping must never stop the server
            _log.warning("guest sweep failed: %r", exc)
        await asyncio.sleep(_SWEEP_EVERY_S)


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    # Pay the Upstash TLS handshake before the first user request (measured
    # >2s cold — it would otherwise blow the per-call timeout on that request).
    # Best-effort: a failure here must never block boot (errors degrade).
    try:
        await redis_client.warm_up()
    except Exception as exc:  # noqa: BLE001 — warm-up is an optimization, not a gate
        _log.warning("redis warm-up failed; will warm on first use", extra={"reason": repr(exc)})
    # Idempotent collection/index setup (spec E2 Req 5: "called on startup
    # too"). Best-effort for the same reason — a half-configured dev box must
    # still boot.
    try:
        await ensure_collection()
    except Exception as exc:  # noqa: BLE001 — collection setup is not a boot gate
        _log.warning("vector store setup failed", extra={"reason": repr(exc)})
    # Loading the model takes seconds on a slow server: not during the first question.
    try:
        await embeddings.embed_questions(["warm up"])
    except Exception as exc:  # noqa: BLE001 — sign-in and the documents list still work
        _log.error("embedding model not available: %r", exc)
    sweep = asyncio.create_task(_sweep_guests())
    yield
    sweep.cancel()
    with suppress(asyncio.CancelledError):
        await sweep
    await get_vector_store().close()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="DocChat", version="0.1.0", lifespan=_lifespan)

    # Added before CORS, so CORS wraps it and browsers can read the 413. The extra
    # megabyte leaves room for the multipart envelope, so a file slightly over the
    # limit still gets the friendlier message from `api/documents.py`.
    app.add_middleware(BodyLimitMiddleware, max_bytes=(settings.MAX_DOC_MB + 1) * 1024 * 1024)

    # CORS: the SSE client lives on a different origin (Cloudflare Pages).
    # FRONTEND_ORIGIN is comma-separated (prod Pages domain + localhost for
    # dev testing against the live backend) — concrete origins only, never
    # "*" alongside credentials.
    origins = [origin.strip() for origin in settings.FRONTEND_ORIGIN.split(",") if origin.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(AIError)
    async def ai_not_usable(_request: Request, exc: AIError) -> JSONResponse:
        status = 429 if exc.code == "demo_limit" else 400
        return JSONResponse(status_code=status, content={"error": exc.code, "detail": exc.detail})

    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(documents.router)
    app.include_router(chat.router)

    return app


app = create_app()
