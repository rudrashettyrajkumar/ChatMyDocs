"""Single source of truth for all configuration.

CLAUDE.md invariant #3: every model ID, key, and limit reaches the code from an
environment variable *through this module* — never `os.getenv` elsewhere, never
a hardcoded model string in agent code. Values mirror ARCHITECTURE.md §4/§7/§9.
"""

import logging
from functools import lru_cache
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_log = logging.getLogger("docchat.config")

# Keys that MUST be present before prod traffic. The LLM gateways, the two data
# stores, and the JWT signing secret are all load-bearing: a prod box that can
# neither reach a model, persist a vector, nor sign an auth token is broken.
REQUIRED_IN_PROD: tuple[str, ...] = (
    "OPENROUTER_API_KEY",
    "GROQ_API_KEY",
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

    # --- Models (migrate by changing env alone; never touch agent code) --
    # Gemini models served VIA OpenRouter (one gateway, one key); Groq is the
    # failover (ARCHITECTURE §4). The key for each model is derived from its
    # provider prefix in llm_router._key_for.
    REWRITER_MODEL: str = "openrouter/google/gemini-3.1-flash-lite"
    ANSWERER_MODEL: str = "openrouter/google/gemini-3-flash-preview"
    # Tried for both roles when the primary fails. Keep it on another provider.
    FALLBACK_MODEL: str = "groq/openai/gpt-oss-120b"
    # Changing this needs every document to be uploaded again: vectors from two
    # models are not comparable.
    EMBED_MODEL: str = "openrouter/google/gemini-embedding-001"

    # --- Provider credentials -------------------------------------------
    OPENROUTER_API_KEY: str | None = None  # primary gateway (all LLM + embeddings)
    GROQ_API_KEY: str | None = None  # failover provider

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
    QDRANT_COLLECTION: str = "docchat_chunks"
    UPSTASH_URL: str | None = None
    UPSTASH_TOKEN: str | None = None

    # --- Tunables (ARCHITECTURE §7/§9, spec E1 Req 1) ---------------------
    MAX_CONCURRENT_LLM_CALLS: int = 8
    MAX_DOC_MB: int = 10
    MAX_PAGES: int = 100
    MAX_DOCS_PER_SESSION: int = 3
    MAX_QUESTIONS_PER_DAY: int = 25
    MAX_UPLOADS_PER_IP_DAY: int = 10
    # Text extracted from one PDF. A small file can expand to far more text than
    # its size suggests, and every chunk is a paid embedding.
    MAX_DOC_CHARS: int = 1_000_000
    # Per caller IP (`utils/client_ip.py`), except the per-email login limit,
    # which slows down password guessing spread over many addresses.
    RATE_LOGIN_PER_IP_15MIN: int = 20
    RATE_LOGIN_PER_EMAIL_HOUR: int = 50
    RATE_REGISTER_PER_IP_HOUR: int = 10
    # The header your hosting proxy sets to the real client address (Render:
    # CF-Connecting-IP, Railway: X-Real-IP). Leave empty when nothing sits in
    # front of the app: clients could forge it.
    CLIENT_IP_HEADER: str = ""
    RELEVANCE_THRESHOLD: float = 0.30
    CHUNK_TOKENS: int = 450
    CHUNK_OVERLAP: int = 80
    # The rolling window for the per-day question quota (the "day" in
    # MAX_QUESTIONS_PER_DAY). Since auth landed, accounts and their documents
    # persist indefinitely; this no longer governs data expiry.
    SESSION_TTL_HOURS: int = 24
    EMBED_BATCH_SIZE: int = 100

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
