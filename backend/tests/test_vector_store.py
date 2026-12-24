"""One set of behaviour tests for both vector stores, against real engines: Qdrant's
in-memory mode, and Postgres with pgvector at TEST_DATABASE_URL (CI sets it; without it
those cases are skipped)."""

from __future__ import annotations

import os
import uuid
from types import SimpleNamespace

import pytest

from backend.agents import retrieval_agent
from backend.scripts import cleanup_expired
from backend.tests.conftest import AI
from backend.utils import qdrant_client, vector_store
from backend.utils.config import REQUIRED_IN_PROD, Settings, get_settings
from backend.utils.embeddings import EMBED_DIM
from backend.utils.vector_store import Point, clean_dsn, get_vector_store

_URL = os.environ.get("TEST_DATABASE_URL")
_needs_postgres = pytest.mark.skipif(not _URL, reason="TEST_DATABASE_URL is not set")


def _vec(*start: float) -> list[float]:
    return [*start, *[0.0] * (EMBED_DIM - len(start))]


def _point(
    session: str, doc: str, vector: list[float], text: str, created_at=1000.5, embed_model="m"
) -> Point:
    payload = {
        "session_id": session,
        "doc_id": doc,
        "filename": "policy.pdf",
        "page_start": 2,
        "page_end": 3,
        "chunk_index": 7,
        "text": text,
        "created_at": created_at,
        "embed_model": embed_model,
    }
    return Point(str(uuid.uuid4()), vector, payload)


@pytest.fixture(params=["qdrant", pytest.param("pgvector", marks=_needs_postgres)])
async def world(request, monkeypatch):
    """The store, plus two accounts (a, b) and their document ids (a1, a2, b1)."""
    monkeypatch.setenv("VECTOR_STORE", request.param)
    if request.param == "pgvector":
        monkeypatch.setenv("DATABASE_URL", _URL)
        monkeypatch.setattr(vector_store, "_pool", None)
    else:
        from qdrant_client import AsyncQdrantClient

        monkeypatch.setattr(qdrant_client, "_client", AsyncQdrantClient(":memory:"))
    get_settings.cache_clear()
    ids = SimpleNamespace(**{name: str(uuid.uuid4()) for name in ("a", "b", "a1", "a2", "b1")})
    ids.store = get_vector_store()
    await ids.store.ensure()
    await ids.store.ensure()  # every start repeats it
    yield ids
    for doc in (ids.a1, ids.a2, ids.b1):
        await ids.store.delete_document(doc, session_id=None)
    await ids.store.close()


async def _texts(world, session: str, vector: list[float] | None = None) -> list[str]:
    hits = await world.store.search(
        vector or _vec(1.0), session_id=session, embed_model="m", limit=10
    )
    return [hit.payload["text"] for hit in hits]


async def test_scores_are_cosine_similarity_and_best_comes_first(world):
    await world.store.upsert(
        [
            _point(world.a, world.a1, _vec(0.0, 2.0), "unrelated"),
            _point(world.a, world.a1, _vec(-1.0), "opposite"),
            _point(world.a, world.a1, _vec(3.0, 4.0), "close"),  # cos = 3/5, whatever the length
            _point(world.a, world.a1, _vec(5.0), "same"),
        ]
    )
    hits = await world.store.search(_vec(1.0), session_id=world.a, embed_model="m", limit=10)
    assert [h.payload["text"] for h in hits] == ["same", "close", "unrelated", "opposite"]
    assert [h.score for h in hits] == pytest.approx([1.0, 0.6, 0.0, -1.0], abs=1e-6)
    two = await world.store.search(_vec(1.0), session_id=world.a, embed_model="m", limit=2)
    assert len(two) == 2


async def test_payload_and_id_come_back_unchanged(world):
    point = _point(world.a, world.a1, _vec(1.0), "Größe: 140 cm 'quoted' \"$1\" 🙂")
    await world.store.upsert([point])
    (hit,) = await world.store.search(_vec(1.0), session_id=world.a, embed_model="m", limit=5)
    assert (hit.id, hit.payload) == (point.id, point.payload)


async def test_an_account_never_sees_another_accounts_chunks(world):
    # B's chunks are the better match, so only the filter can keep them out.
    await world.store.upsert(
        [_point(world.b, world.b1, _vec(1.0), f"secret of B {i}") for i in range(12)]
        + [_point(world.a, world.a1, _vec(0.1, 1.0), "A")]
    )
    assert await _texts(world, world.a) == ["A"]
    assert len(await _texts(world, world.b)) == 10
    assert await _texts(world, str(uuid.uuid4())) == []


async def test_upserting_again_replaces_the_chunk(world):
    point = _point(world.a, world.a1, _vec(1.0), "old")
    await world.store.upsert([point])
    await world.store.upsert([Point(point.id, _vec(0.0, 1.0), {**point.payload, "text": "new"})])
    (hit,) = await world.store.search(_vec(0.0, 1.0), session_id=world.a, embed_model="m", limit=5)
    assert (hit.payload["text"], round(hit.score, 6)) == ("new", 1.0)


async def test_deleting_removes_one_document_of_its_owner(world):
    await world.store.upsert(
        [
            _point(world.a, world.a1, _vec(1.0), "a1"),
            _point(world.a, world.a2, _vec(1.0), "a2"),
            _point(world.b, world.b1, _vec(1.0), "b1"),
        ]
    )
    await world.store.delete_document(world.b1, session_id=world.a)  # not the owner
    await world.store.delete_document(world.a1, session_id=world.a)
    assert (await _texts(world, world.a), await _texts(world, world.b)) == (["a2"], ["b1"])
    await world.store.ping()


@pytest.mark.parametrize(("similarity", "low"), [(0.31, False), (0.29, True)])
async def test_the_relevance_threshold_means_the_same(world, monkeypatch, similarity, low):
    async def embed(texts, ai, model):
        return [_vec(1.0)]

    monkeypatch.setattr(retrieval_agent, "embed", embed)
    vector = _vec(similarity, (1 - similarity**2) ** 0.5)
    await world.store.upsert([_point(world.a, world.a1, vector, "x")])
    result = await retrieval_agent.retrieve(["q"], world.a, AI, ["m"])
    assert (len(result.chunks), result.low_relevance) == (1, low)


async def test_cleanup_removes_old_uploads_that_no_account_owns(world, monkeypatch):
    class Redis:
        async def hgetall(self, key):
            # Only the documents of this test can be orphans, whatever else is stored.
            return {} if key.endswith((world.a1, world.a2)) else {"filename": "x"}

    monkeypatch.setattr(cleanup_expired, "get_redis", Redis)
    await world.store.upsert(
        [
            _point(world.a, world.a1, _vec(1.0), "old orphan"),
            _point(world.a, world.a2, _vec(1.0), "upload still running", created_at=9e9),
            _point(world.b, world.b1, _vec(1.0), "owned"),
        ]
    )
    assert await cleanup_expired.cleanup_expired(dry_run=True) == 1
    assert await cleanup_expired.cleanup_expired() == 1
    assert await _texts(world, world.a) == ["upload still running"]
    assert await _texts(world, world.b) == ["owned"]


@_needs_postgres
@pytest.mark.parametrize("world", ["pgvector"], indirect=True)
async def test_postgres_guards(world):
    point = _point(world.a, world.a1, _vec(1.0), "nul\x00 from a PDF")
    await world.store.upsert([point])
    assert await _texts(world, world.a) == ["nul from a PDF"]

    # The id of another account's chunk cannot be used to overwrite it.
    stolen = _point(world.b, world.b1, _vec(1.0), "overwritten")
    await world.store.upsert([Point(point.id, stolen.vector, stolen.payload)])
    assert await _texts(world, world.a) == ["nul from a PDF"]
    assert await _texts(world, world.b) == []

    # Text and ids that look like SQL are data.
    evil = "x'); DROP TABLE docchat_chunks; --"
    await world.store.upsert([_point(world.a, world.a2, _vec(0.9, 0.1), evil)])
    assert await _texts(world, "' OR '1'='1") == []
    assert await _texts(world, world.a) == ["nul from a PDF", evil]

    # A failing batch stores nothing.
    bad = _point(world.b, world.b1, _vec(1.0), "bad")
    with pytest.raises(Exception, match="dimensions"):
        await world.store.upsert(
            [_point(world.b, world.b1, _vec(1.0), "half"), Point(bad.id, [1.0], bad.payload)]
        )
    assert await _texts(world, world.b) == []


@pytest.mark.parametrize(
    ("store", "needed"), [("pgvector", "DATABASE_URL"), ("qdrant", "QDRANT_URL")]
)
def test_prod_requires_the_settings_of_the_chosen_store(monkeypatch, store, needed):
    monkeypatch.delenv("QDRANT_URL")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    keys = {"ENV": "prod", "VECTOR_STORE": store, **dict.fromkeys(REQUIRED_IN_PROD, "x")}
    with pytest.raises(ValueError, match=needed):
        Settings(_env_file=None, **keys)
    Settings(_env_file=None, **{**keys, "DATABASE_URL": "x", "QDRANT_URL": "x"})


def test_neon_connection_string_is_accepted_as_copied():
    given = "postgresql://u:p%40s@h.neon.tech/db?sslmode=require&channel_binding=require"
    assert clean_dsn(given) == "postgresql://u:p%40s@h.neon.tech/db?sslmode=require"
    assert clean_dsn("postgresql://u:p@h/db") == "postgresql://u:p@h/db"
