"""Single source of truth for all configuration.

Every key and limit reaches the code from an environment variable *through this
module*, never `os.getenv` elsewhere. The exception is a visitor's own AI key and models,
which come with each request (`ai.py`).
"""

import logging
from functools import lru_cache
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_log = logging.getLogger("docchat.config")

# Keys that MUST be present before prod traffic: a prod box that can neither persist
# a document nor sign an auth token is broken.
REQUIRED_IN_PROD: tuple[str, ...] = (
    "UPSTASH_URL",
    "UPSTASH_TOKEN",
    "JWT_SECRET",
)


class Settings(BaseSettings):
    """Typed, env-backed settings. Reads `.env` if present (dev only)."""

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # --- Runtime ---------------------------------------------------------
    ENV: str = "dev"
    FRONTEND_ORIGIN: str = "http://localhost:5173"

    # --- Demo mode: the free models that answer visitors without a key ------
    # Free models ONLY. `ai.Target.check` refuses to send any other model with these
    # keys, and startup fails on one. Visitors with their own key choose their own.
    # `python -m backend.scripts.check_models` reports retired models.
    DEMO_REWRITER_MODEL: str = "groq/openai/gpt-oss-20b"
    DEMO_ANSWERER_MODEL: str = "groq/openai/gpt-oss-120b"
    # Comma-separated, tried in order. Each Groq model has limits of its own, so the
    # smaller one often still answers when the first is at its limit. OpenRouter's free
    # models are rate-limited often; that one is for an outage of Groq.
    DEMO_FALLBACK_MODELS: str = "groq/openai/gpt-oss-20b,openrouter/google/gemma-4-31b-it:free"
    # Optional: without them the site still works with a visitor's own key.
    OPENROUTER_API_KEY: str | None = None
    GROQ_API_KEY: str | None = None

    # Model calls per UTC day for all demo visitors together, counted before each call.
    # A question makes two. The provider accounts are shared with HelpFlow (150 calls a
    # day), and Groq's free limits are per account and model: 100 requests and 200K tokens
    # a day, 8K tokens a minute. An answer here uses about 5K tokens.
    DEMO_CHAT_DAILY: int = 60
    # Per visitor address, so that one person cannot use up the day.
    DEMO_QUESTIONS_PER_IP_DAY: int = 10

    # --- Auth (self-contained email/password → our own HS256 JWT) --------
    # JWT_SECRET signs every session token; keep it long + random in prod.
    # Users persist in Upstash (no TTL) so accounts outlive the 24h data window.
    JWT_SECRET: str | None = None
    JWT_TTL_DAYS: int = 7

    # --- Data stores -------------------------------------------------------
    # Where the vectors are: "qdrant", or "pgvector" for the Postgres database at
    # DATABASE_URL (utils/vector_store.py). Changing it needs a new upload.
    VECTOR_STORE: Literal["qdrant", "pgvector"] = "qdrant"
    DATABASE_URL: str | None = None  # only for pgvector
    QDRANT_URL: str | None = None
    QDRANT_API_KEY: str | None = None
    QDRANT_COLLECTION: str = "docchat_chunks_384"  # 384 = the embedding dimension
    UPSTASH_URL: str | None = None
    UPSTASH_TOKEN: str | None = None

    # --- Tunables (ARCHITECTURE §7/§9, spec E1 Req 1) ---------------------
    LOCAL_MODEL_DIR: str = "models"  # the image ships the model (Dockerfile)
    MAX_CONCURRENT_LLM_CALLS: int = 8
    MAX_DOC_MB: int = 10
    # At 0.1 CPU (free hosting) a page takes about 6 seconds to embed, so 30 take 3 minutes.
    MAX_PAGES: int = 30
    MAX_DOCS_PER_SESSION: int = 3
    MAX_QUESTIONS_PER_DAY: int = 25
    MAX_UPLOADS_PER_IP_DAY: int = 10
    # The longest answer, reasoning included. It protects the visitor's credit.
    MAX_ANSWER_TOKENS: int = 2000
    # Text extracted from one PDF. A small file can expand to far more text than
    # its size suggests, and every chunk costs CPU time.
    MAX_DOC_CHARS: int = 150_000
    # Per caller IP (`utils/client_ip.py`), except the per-email login limit,
    # which slows down password guessing spread over many addresses.
    RATE_LOGIN_PER_IP_15MIN: int = 20
    RATE_LOGIN_PER_EMAIL_HOUR: int = 50
    RATE_REGISTER_PER_IP_HOUR: int = 10
    # The header your hosting proxy sets to the real client address (Render:
    # CF-Connecting-IP, Railway: X-Real-IP). Leave empty when nothing sits in
    # front of the app: clients could forge it.
    CLIENT_IP_HEADER: str = ""
    # Below it, the model is told that the passages may not answer the question. Measured
    # with the local embedding model on 3 documents: at 0.50, 3 of 35 answerable questions
    # score below it, and 8 of 29 others above it.
    RELEVANCE_THRESHOLD: float = 0.50
    CHUNK_TOKENS: int = 450
    CHUNK_OVERLAP: int = 80
    # The rolling window for the per-day question quota (the "day" in
    # MAX_QUESTIONS_PER_DAY). Since auth landed, accounts and their documents
    # persist indefinitely; this no longer governs data expiry.
    SESSION_TTL_HOURS: int = 24
    # Guest accounts (services/guests.py). Registered accounts have no time limit.
    GUEST_TTL_HOURS: int = 24
    EMBED_BATCH_SIZE: int = 4  # small, so that slow servers show progress

    @property
    def demo_fallbacks(self) -> list[str]:
        return [name.strip() for name in self.DEMO_FALLBACK_MODELS.split(",") if name.strip()]

    @model_validator(mode="after")
    def _demo_models_are_free(self) -> "Settings":
        from backend.utils.ai import is_free  # it imports this module

        chat = [self.DEMO_REWRITER_MODEL, self.DEMO_ANSWERER_MODEL, *self.demo_fallbacks]
        paid = [name for name in chat if not is_free(*name.partition("/")[::2])]
        if paid:
            raise ValueError(f"The demo may only use free models, not: {', '.join(paid)}")
        return self

    @model_validator(mode="after")
    def _require_keys_in_prod(self) -> "Settings":
        """Fail fast in prod on any missing required key; warn-only in dev.

        Errors degrade, never break: a half-configured *dev* box should still
        boot so the developer can work on the parts that are wired up. A
        half-configured *prod* box must never accept traffic.
        """
        if self.ENV == "prod" and not self.CLIENT_IP_HEADER:
            _log.warning(
                "CLIENT_IP_HEADER is not set: behind a proxy, all visitors share one rate limit."
            )
        in_postgres = self.VECTOR_STORE == "pgvector"
        store_keys = ("DATABASE_URL",) if in_postgres else ("QDRANT_URL", "QDRANT_API_KEY")
        missing = [k for k in REQUIRED_IN_PROD + store_keys if not getattr(self, k)]
        if not missing:
            return self
        if self.ENV == "prod":
            raise ValueError(f"Missing required config in prod: {', '.join(missing)}")
        _log.warning(
            "Config incomplete (ENV=%s): missing %s — dev boot continues.",
            self.ENV,
            ", ".join(missing),
        )
        return self


@lru_cache
def get_settings() -> Settings:
    """Lazily-built, cached settings singleton."""
    return Settings()
