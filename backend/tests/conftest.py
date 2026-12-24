"""Shared fixtures. External services are mocked here so tests never hit real
APIs.
"""

import uuid
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from backend.utils.ai import EMBED_MODELS, own_ai
from backend.utils.llm_router import _Failed

# A full set of required env vars so `create_app()` never warns/fails during
# collection, independent of whatever the developer's real .env holds.
_TEST_ENV = {
    "ENV": "dev",
    "QDRANT_URL": "http://qdrant.test",
    "QDRANT_API_KEY": "test-qdrant-key",
    "UPSTASH_URL": "http://upstash.test",
    "UPSTASH_TOKEN": "test-upstash-token",
    "OPENROUTER_API_KEY": "sk-or-v1-server-SECRET",
    "GROQ_API_KEY": "gsk_server-SECRET",
    "JWT_SECRET": "test-jwt-secret-not-for-production",
}


#: What the website sends with every upload and question.
AI_KEY = "sk-or-v1-0123456789abcdefSECRET"
AI = own_ai(AI_KEY, "vendor/chat", EMBED_MODELS[0])


def bearer(sub: str | None = None) -> dict[str, str]:
    """The headers of a signed-in visitor with an own key, for a given tenant/account id.

    Data-route tests only need a signed token whose `sub` matches the id their
    faked Redis/Qdrant state is keyed on — no real user record required, since
    the data-route auth dependency is decode-only (`get_current_user_id`).
    """
    from backend.middleware.jwt_auth import issue_jwt

    sub = sub or str(uuid.uuid4())
    token = issue_jwt(user_id=sub, email="t@example.com")
    return {"Authorization": f"Bearer {token}", "X-AI-Key": AI_KEY}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    """Populate required env vars and clear the settings cache per test.

    Also disables reading the developer's real `.env`: tests must be hermetic,
    driven solely by `_TEST_ENV`, so the "missing key" config tests can actually
    observe a key as missing instead of it leaking in from a populated `.env`.
    """
    from backend.utils.config import Settings, get_settings

    # Clear any ambient value for a Settings field we don't explicitly pin, so
    # defaults are honoured. A test that wants an override still sets it after this autouse runs.
    for field in Settings.model_fields:
        if field not in _TEST_ENV:
            monkeypatch.delenv(field, raising=False)
    for key, value in _TEST_ENV.items():
        monkeypatch.setenv(key, value)

    monkeypatch.setitem(Settings.model_config, "env_file", None)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _fresh_local_limits():
    """Unit tests have no Redis, so limits count in process memory, and every test
    client shares one address. Start each test at zero."""
    from backend.middleware import rate_limit

    rate_limit._local_counts.clear()
    rate_limit._uploads.clear()


@pytest.fixture
def app():
    from backend.main import create_app

    return create_app()


@pytest.fixture
def client(app):
    return TestClient(app)


class _LLMCallGuard:
    """Counts requests to any model. `call_count` stays 0 on a path that must never
    touch one (e.g. the guardrail rail)."""

    def __init__(self) -> None:
        self.call_count = 0


@pytest.fixture
def assert_no_llm_calls():
    """Count every request to a chat or embedding model and yield the counter.

    `llm_router._post` and `embeddings._embed_batch` are the only two places that
    contact one. The stubs fail instead of raising a test error, so a swallowing
    try/except can't hide the call from the count.
    """
    guard = _LLMCallGuard()

    async def _chat(*args, **kwargs):
        guard.call_count += 1
        raise _Failed(None)
        yield  # pragma: no cover - makes this an async generator function

    async def _embed(*args, **kwargs):
        guard.call_count += 1
        raise AI.error(None, "vendor/embed")

    with (
        patch("backend.utils.llm_router._post", _chat),
        patch("backend.utils.embeddings._embed_batch", _embed),
    ):
        yield guard
