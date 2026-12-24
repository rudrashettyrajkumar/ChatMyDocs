"""Text embeddings on this server's own CPU: no key, no quota, no provider outage.

The model is bge-small-en-v1.5 (BAAI, MIT licence; English, 384 dimensions, up to 512
tokens) as the int8 ONNX export of Xenova, about 34 MB. The files are pinned by revision
and SHA-256 and are downloaded when the image is built, never while the app runs:

    python -m backend.utils.local_embeddings <folder>

This module knows nothing about the rest of the app, so another project can copy it.
"""

from __future__ import annotations

import asyncio
import hashlib
import sys
import threading
import urllib.request
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

MODEL_NAME = "bge-small-en-v1.5"
DIMENSIONS = 384
MAX_TOKENS = 512

_BASE = (
    "https://huggingface.co/Xenova/bge-small-en-v1.5/resolve/"
    "ea104dacec62c0de699686887e3f920caeb4f3e3/"
)
_FILES = {  # file name: (path in the repository, SHA-256)
    "model.onnx": (
        "onnx/model_quantized.onnx",
        "6c9c6101a956d62dfb5e7190c538226c0c5bb9cb27b651234b6df063ee7dbfe4",
    ),
    "tokenizer.json": (
        "tokenizer.json",
        "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66",
    ),
}
# The model was trained with this in front of questions, and nothing in front of passages.
_QUERY_PREFIX = "Represent this sentence for searching relevant passages: "

# One worker, one text per job: a question waits for one passage of a running crawl, not
# for all of them, and the event loop is never blocked.
_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="embed")
_lock = threading.Lock()
_loaded: dict[str, tuple[Any, Any]] = {}


def download(folder: str | Path) -> None:
    """Fetch the pinned files into `folder`. Raises if a file is not the expected one."""
    target = Path(folder) / MODEL_NAME
    target.mkdir(parents=True, exist_ok=True)
    for name, (path, sha256) in _FILES.items():
        with urllib.request.urlopen(_BASE + path, timeout=120) as response:  # noqa: S310
            data = response.read()
        if hashlib.sha256(data).hexdigest() != sha256:
            raise RuntimeError(f"{name} does not have the expected SHA-256")
        (target / name).write_bytes(data)


def _load(folder: str) -> tuple[Any, Any]:
    with _lock:
        if folder not in _loaded:
            import onnxruntime
            from tokenizers import Tokenizer

            path = Path(folder) / MODEL_NAME
            tokenizer = Tokenizer.from_file(str(path / "tokenizer.json"))
            tokenizer.no_padding()
            tokenizer.enable_truncation(MAX_TOKENS)
            options = onnxruntime.SessionOptions()
            # ONNX starts a thread per core by default, and they busy-wait for work.
            options.intra_op_num_threads = 1
            options.inter_op_num_threads = 1
            options.enable_cpu_mem_arena = False  # the arena never gives memory back
            session = onnxruntime.InferenceSession(
                str(path / "model.onnx"), options, providers=["CPUExecutionProvider"]
            )
            _loaded[folder] = (tokenizer, session)
        return _loaded[folder]


def _embed_one(folder: str, text: str) -> list[float]:
    import numpy as np

    tokenizer, session = _load(folder)
    encoded = tokenizer.encode(text)
    output = session.run(
        None,
        {
            "input_ids": np.array([encoded.ids], dtype=np.int64),
            "attention_mask": np.array([encoded.attention_mask], dtype=np.int64),
            "token_type_ids": np.array([encoded.type_ids], dtype=np.int64),
        },
    )[0]
    vector = output[0, 0]  # the [CLS] token stands for the whole text
    return (vector / np.linalg.norm(vector)).tolist()


async def embed(texts: Sequence[str], *, folder: str, query: bool = False) -> list[list[float]]:
    """Unit vectors for `texts`, in order. `query=True` for questions, False for passages."""
    loop = asyncio.get_running_loop()
    prefix = _QUERY_PREFIX if query else ""
    return [
        await loop.run_in_executor(_worker, _embed_one, folder, prefix + text) for text in texts
    ]


if __name__ == "__main__":
    download(sys.argv[1])
