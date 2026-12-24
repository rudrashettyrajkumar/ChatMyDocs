"""Health: each dependency mocked up/down → correct aggregate status
(spec E1 Required tests)."""

from unittest.mock import AsyncMock, patch


def _get(client, *, qdrant_ok, redis_ok, llm_ok):
    with (
        patch(
            "backend.api.health._check_vectors",
            new=AsyncMock(side_effect=None if qdrant_ok else RuntimeError("down")),
        ),
        patch(
            "backend.api.health._check_redis",
            new=AsyncMock(side_effect=None if redis_ok else RuntimeError("down")),
        ),
        patch(
            "backend.api.health._check_llm",
            new=AsyncMock(side_effect=None if llm_ok else RuntimeError("down")),
        ),
    ):
        return client.get("/health")


def test_all_up_returns_ok(client):
    resp = _get(client, qdrant_ok=True, redis_ok=True, llm_ok=True)
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "vectors": "ok", "redis": "ok", "llm": "ok"}


def test_one_down_is_degraded_but_200(client):
    resp = _get(client, qdrant_ok=True, redis_ok=False, llm_ok=True)
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "degraded"
    assert body["redis"] == "down"
    assert body["vectors"] == "ok"
    assert body["llm"] == "ok"


def test_all_down_is_503(client):
    resp = _get(client, qdrant_ok=False, redis_ok=False, llm_ok=False)
    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "degraded"
    assert body["vectors"] == "down"
    assert body["redis"] == "down"
    assert body["llm"] == "down"


async def test_probe_never_raises():
    from backend.api.health import _probe

    async def _boom():
        raise TimeoutError("simulated")

    assert await _probe("x", _boom) == "down"


def test_livez_answers_without_touching_a_dependency(client, monkeypatch):
    from backend.api import health

    async def unexpected():
        raise AssertionError("/livez must not call a dependency")

    for name in [n for n in vars(health) if n.startswith("_check_")]:
        monkeypatch.setattr(health, name, unexpected)
    resp = client.get("/livez")
    assert (resp.status_code, resp.json()) == (200, {"status": "ok"})
