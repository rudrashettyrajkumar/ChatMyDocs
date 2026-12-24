"""Embeddings, made on this server for documents and questions alike.

No key and no provider limit is involved, and every document stays searchable whatever
model answers the questions. `local_embeddings.py` is shared with HelpFlow.

A passage costs about 0.3 s of CPU, which is seconds on a free server. The sample
document, the first thing most visitors open, therefore comes with its vectors
(`scripts/build_sample.py`).
"""

from __future__ import annotations

import base64
import hashlib
import json
from array import array
from functools import lru_cache
from pathlib import Path

from backend.utils import local_embeddings
from backend.utils.config import get_settings

EMBED_DIM = local_embeddings.DIMENSIONS
SAMPLE_VECTORS = Path(__file__).resolve().parents[1] / "sample_vectors.json"


def text_key(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def pack(vector: list[float]) -> str:
    return base64.b64encode(array("f", vector).tobytes()).decode()


@lru_cache(maxsize=1)
def prepared_vectors() -> dict[str, list[float]]:
    saved = json.loads(SAMPLE_VECTORS.read_text(encoding="utf-8"))
    return {key: array("f", base64.b64decode(data)).tolist() for key, data in saved.items()}


async def embed_passages(texts: list[str]) -> list[list[float]]:
    vectors = {text: prepared_vectors().get(text_key(text)) for text in texts}
    missing = [text for text, vector in vectors.items() if vector is None]
    made = await local_embeddings.embed(missing, folder=get_settings().LOCAL_MODEL_DIR)
    vectors.update(zip(missing, made, strict=True))
    return [vectors[text] for text in texts]


async def embed_questions(texts: list[str]) -> list[list[float]]:
    return await local_embeddings.embed(texts, folder=get_settings().LOCAL_MODEL_DIR, query=True)
