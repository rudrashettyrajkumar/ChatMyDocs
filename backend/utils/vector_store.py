"""Where chunk vectors live: Qdrant or Postgres with pgvector (`VECTOR_STORE`).

Everything the app does with vectors goes through these few methods, so both stores
behave the same and `tests/test_vector_store.py` checks them with the same tests.

`session_id` (the account) is a required argument of `search` and part of every query:
a caller cannot forget it. So is `embed_model`: vectors of two models are not
comparable, and a visitor may change the model between two uploads. Scores are cosine
similarity in both stores, so RELEVANCE_THRESHOLD means the same.

pgvector searches exactly, without an index on the vectors: an account has a few hundred
chunks, and an approximate index would lose results when filtering. (An HNSW index on
`vector` would allow up to 2000 dimensions.)
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import urlsplit, urlunsplit

from backend.utils.config import get_settings
from backend.utils.embeddings import EMBED_DIM
from backend.utils.qdrant_client import get_qdrant

if TYPE_CHECKING:
    import asyncpg


@dataclass(frozen=True)
class Point:
    id: str
    vector: list[float]
    payload: dict[str, Any]


@dataclass(frozen=True)
class Hit:
    id: str
    score: float  # cosine similarity, 1.0 = same direction
    payload: dict[str, Any]


class VectorStore(Protocol):
    async def ensure(self) -> None: ...
    async def ping(self) -> None: ...
    async def close(self) -> None: ...
    async def upsert(self, points: Sequence[Point]) -> None: ...
    async def search(
        self, vector: list[float], *, session_id: str, embed_model: str, limit: int
    ) -> list[Hit]: ...
    async def delete_document(self, doc_id: str, *, session_id: str | None) -> None: ...
    async def doc_ids_before(self, cutoff: float) -> set[str]: ...


class QdrantStore:
    @property
    def _collection(self) -> str:
        return get_settings().QDRANT_COLLECTION

    async def ensure(self) -> None:
        from qdrant_client import models

        client = get_qdrant()
        if not await client.collection_exists(self._collection):
            await client.create_collection(
                collection_name=self._collection,
                vectors_config=models.VectorParams(size=EMBED_DIM, distance=models.Distance.COSINE),
            )
        keyword, number = models.PayloadSchemaType.KEYWORD, models.PayloadSchemaType.FLOAT
        for field, schema in {
            "session_id": keyword,
            "doc_id": keyword,
            "embed_model": keyword,
            "created_at": number,
        }.items():
            # Repeating this for an existing index changes nothing.
            await client.create_payload_index(
                collection_name=self._collection, field_name=field, field_schema=schema
            )

    async def ping(self) -> None:
        await get_qdrant().get_collections()

    async def close(self) -> None:
        """The shared client lives as long as the process."""

    async def upsert(self, points: Sequence[Point]) -> None:
        from qdrant_client import models

        structs = [models.PointStruct(id=p.id, vector=p.vector, payload=p.payload) for p in points]
        await get_qdrant().upsert(collection_name=self._collection, points=structs)

    async def search(
        self, vector: list[float], *, session_id: str, embed_model: str, limit: int
    ) -> list[Hit]:
        response = await get_qdrant().query_points(
            collection_name=self._collection,
            query=vector,
            query_filter=self._where(session_id=session_id, embed_model=embed_model),
            limit=limit,
            with_payload=True,
        )
        return [Hit(str(p.id), p.score, p.payload or {}) for p in response.points]

    async def delete_document(self, doc_id: str, *, session_id: str | None) -> None:
        fields = {"doc_id": doc_id} | ({"session_id": session_id} if session_id else {})
        await get_qdrant().delete(
            collection_name=self._collection, points_selector=self._where(**fields)
        )

    async def doc_ids_before(self, cutoff: float) -> set[str]:
        from qdrant_client import models

        older = models.FieldCondition(key="created_at", range=models.Range(lt=cutoff))
        found: set[str] = set()
        offset = None
        while True:
            points, offset = await get_qdrant().scroll(
                collection_name=self._collection,
                scroll_filter=models.Filter(must=[older]),
                with_payload=["doc_id"],
                with_vectors=False,
                limit=256,
                offset=offset,
            )
            found |= {p.payload["doc_id"] for p in points if p.payload}
            if offset is None:
                return found

    @staticmethod
    def _where(**fields: str) -> Any:
        from qdrant_client import models

        return models.Filter(
            must=[
                models.FieldCondition(key=key, match=models.MatchValue(value=value))
                for key, value in fields.items()
            ]
        )


# Prefixed, so the table can share a database with another app.
_SCHEMA = f"""
CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS docchat_chunks (
  id          uuid PRIMARY KEY,
  session_id  text NOT NULL,
  doc_id      text NOT NULL,
  filename    text NOT NULL,
  page_start  int NOT NULL,
  page_end    int NOT NULL,
  chunk_index int NOT NULL,
  text        text NOT NULL,
  created_at  double precision NOT NULL,
  embed_model text NOT NULL,
  embedding   vector({EMBED_DIM}) NOT NULL
);
CREATE INDEX IF NOT EXISTS docchat_chunks_session ON docchat_chunks (session_id);
CREATE INDEX IF NOT EXISTS docchat_chunks_doc ON docchat_chunks (doc_id);
"""

_CONNECT_TIMEOUT_S = 15.0  # a sleeping Neon database needs a moment
_QUERY_TIMEOUT_S = 15.0

_pool: asyncpg.Pool | None = None


def clean_dsn(dsn: str | None) -> str | None:
    """Drop `channel_binding`, which Neon puts in the string it shows. asyncpg does
    not know it and sends it to the server as a setting, which refuses to connect."""
    if not dsn or "channel_binding" not in dsn:
        return dsn
    parts = urlsplit(dsn)
    query = [pair for pair in parts.query.split("&") if not pair.startswith("channel_binding=")]
    return urlunsplit(parts._replace(query="&".join(query)))


async def _get_pool() -> asyncpg.Pool:
    global _pool
    if _pool is None:
        import asyncpg

        _pool = await asyncpg.create_pool(
            dsn=clean_dsn(get_settings().DATABASE_URL),
            min_size=0,  # nothing stays open, so a free Neon database can go to sleep
            max_size=5,
            max_inactive_connection_lifetime=60.0,
            timeout=_CONNECT_TIMEOUT_S,
            command_timeout=_QUERY_TIMEOUT_S,
            statement_cache_size=0,  # also works through a transaction pooler
        )
    return _pool


def _literal(vector: Sequence[float]) -> str:
    return "[" + ",".join(map(repr, map(float, vector))) + "]"


def _text(value: str) -> str:
    return value.replace("\x00", "")  # Postgres text cannot hold NUL characters


class PgVectorStore:
    async def ensure(self) -> None:
        await (await _get_pool()).execute(_SCHEMA)

    async def ping(self) -> None:
        await (await _get_pool()).fetchval("SELECT 1")

    async def close(self) -> None:
        global _pool
        if _pool is not None:
            await _pool.close()
            _pool = None

    async def upsert(self, points: Sequence[Point]) -> None:
        # All or nothing: asyncpg wraps the batch in a transaction. The WHERE keeps an id
        # collision from ever overwriting another account's text.
        await (await _get_pool()).executemany(
            "INSERT INTO docchat_chunks (id, embedding, session_id, doc_id, filename, "
            "page_start, page_end, chunk_index, text, created_at, embed_model) "
            "VALUES ($1, $2::text::vector, $3, $4, $5, $6, $7, $8, $9, $10, $11) "
            "ON CONFLICT (id) DO UPDATE SET embedding = excluded.embedding, "
            "filename = excluded.filename, page_start = excluded.page_start, "
            "page_end = excluded.page_end, chunk_index = excluded.chunk_index, "
            "text = excluded.text, created_at = excluded.created_at, "
            "embed_model = excluded.embed_model "
            "WHERE docchat_chunks.session_id = excluded.session_id",
            [
                (
                    p.id,
                    _literal(p.vector),
                    p.payload["session_id"],
                    p.payload["doc_id"],
                    _text(p.payload["filename"]),
                    p.payload["page_start"],
                    p.payload["page_end"],
                    p.payload["chunk_index"],
                    _text(p.payload["text"]),
                    p.payload["created_at"],
                    p.payload["embed_model"],
                )
                for p in points
            ],
        )

    async def search(
        self, vector: list[float], *, session_id: str, embed_model: str, limit: int
    ) -> list[Hit]:
        rows = await (await _get_pool()).fetch(
            "SELECT id, 1 - (embedding <=> $1::text::vector) AS score, session_id, doc_id, "
            "filename, page_start, page_end, chunk_index, text, created_at, embed_model "
            "FROM docchat_chunks WHERE session_id = $2 AND embed_model = $4 "
            "ORDER BY embedding <=> $1::text::vector LIMIT $3",
            _literal(vector),
            session_id,
            limit,
            embed_model,
        )
        hits = []
        for row in rows:
            payload = dict(row)
            hits.append(Hit(str(payload.pop("id")), payload.pop("score"), payload))
        return hits

    async def delete_document(self, doc_id: str, *, session_id: str | None) -> None:
        await (await _get_pool()).execute(
            "DELETE FROM docchat_chunks "
            "WHERE doc_id = $1 AND ($2::text IS NULL OR session_id = $2)",
            doc_id,
            session_id,
        )

    async def doc_ids_before(self, cutoff: float) -> set[str]:
        rows = await (await _get_pool()).fetch(
            "SELECT DISTINCT doc_id FROM docchat_chunks WHERE created_at < $1", cutoff
        )
        return {row["doc_id"] for row in rows}


def get_vector_store() -> VectorStore:
    return PgVectorStore() if get_settings().VECTOR_STORE == "pgvector" else QdrantStore()
