"""Build the website's prepared sample: hand-written answers about `sample.pdf`, with the
passages the real parser and chunker produce. No AI is involved. Also saves the vectors
of the sample document for `utils/embeddings.py`.

Run after changing the answers, the PDF or the chunk size:
python -m backend.scripts.build_sample
(`tests/test_sample.py` fails when a file is out of date. `--check` compares the saved
vectors with the installed model instead of writing.)
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from backend.ingestion.chunker import chunk_pages
from backend.ingestion.parser import parse_pdf
from backend.utils import local_embeddings
from backend.utils.config import get_settings
from backend.utils.embeddings import SAMPLE_VECTORS, pack, prepared_vectors, text_key

_FRONTEND = Path(__file__).resolve().parents[2] / "frontend"
OUTPUT = _FRONTEND / "src" / "sample" / "run.json"

# (question, answer, one phrase per source). Source [n] is the passage with phrase n.
_TURNS = [
    (
        "What does John do for a living, and what does he think of her illness?",
        "John is a physician. He does not believe that his wife is really sick, and tells "
        "friends and relatives that it is only “temporary nervous depression” [1].\n\n"
        "- He forbids her to work until she is well again [1].\n"
        "- He says that thinking about her condition is the worst thing she can do [1].\n"
        "- He gives her “a schedule prescription for each hour in the day” [2].",
        ["temporary nervous depression", "schedule prescription for each hour"],
    ),
    (
        "What is their room like?",
        "It is a big, airy room at the top of the house, with windows on all sides [1]. It was "
        "a nursery first and then a playground and gymnasium, the narrator thinks, because "
        "the windows are barred and there are rings in the walls [1]. The wallpaper is "
        "stripped off in great patches around the head of the bed [1].",
        ["big, airy room"],
    ),
    (
        "Where is the key to the door at the end of the story?",
        "Outside, by the front steps, under a plantain leaf [1]. The narrator has to repeat "
        "this several times before John goes to look and finds it [1].",
        ["the key is down by the front steps"],
    ),
    (
        "In which year was the house built?",
        "The document does not say when the house was built. It only calls it “a colonial "
        "mansion” [1] and says that it has been empty for years [2].",
        ["A colonial mansion", "has been empty for years"],
    ),
]


def sample_pages() -> list[tuple[int, str]]:
    return parse_pdf((_FRONTEND / "public" / "sample.pdf").read_bytes(), max_pages=100)


def build() -> dict:
    pages = sample_pages()
    chunks = chunk_pages(pages)
    turns = []
    for question, answer, phrases in _TURNS:
        sources = []
        for n, phrase in enumerate(phrases, start=1):
            chunk = next(c for c in chunks if phrase in c.text)
            first, last = chunk.page_start, chunk.page_end
            sources.append(
                {
                    "n": n,
                    "doc_id": "sample",
                    "filename": "sample.pdf",
                    "pages": str(first) if first == last else f"{first}-{last}",
                    "snippet": chunk.text,
                    "score": 1,
                    "cited": True,
                }
            )
        turns.append({"question": question, "answer": answer, "sources": sources})
    return {"pages": len(pages), "chunks": len(chunks), "turns": turns}


async def _vectors() -> dict[str, list[float]]:
    texts = [chunk.text for chunk in chunk_pages(sample_pages())]
    vectors = await local_embeddings.embed(texts, folder=get_settings().LOCAL_MODEL_DIR)
    return dict(zip(map(text_key, texts), vectors, strict=True))


def main() -> None:
    vectors = asyncio.run(_vectors())
    if "--check" in sys.argv:
        saved = prepared_vectors()
        assert saved.keys() == vectors.keys(), "run this script without --check"
        closest = [sum(x * y for x, y in zip(saved[k], v, strict=True)) for k, v in vectors.items()]
        assert min(closest) > 0.98, min(closest)
        print(f"{len(closest)} vectors match, lowest similarity {min(closest):.4f}")
        return
    packed = json.dumps({key: pack(v) for key, v in vectors.items()}, indent=0) + "\n"
    SAMPLE_VECTORS.write_text(packed, encoding="utf-8", newline="\n")
    text = json.dumps(build(), ensure_ascii=False, indent=2) + "\n"
    OUTPUT.write_text(text, encoding="utf-8", newline="\n")
    print(f"Wrote {SAMPLE_VECTORS} and {OUTPUT}")


if __name__ == "__main__":
    main()
