"""The prepared sample must show what the real parser and chunker produce."""

import json
import re

import pytest

from backend.ingestion.chunker import chunk_pages
from backend.scripts.build_sample import OUTPUT, build, sample_pages
from backend.utils import local_embeddings
from backend.utils.embeddings import EMBED_DIM, embed_passages


def test_prepared_sample_is_up_to_date_and_every_citation_has_its_source():
    saved = json.loads(OUTPUT.read_text(encoding="utf-8"))
    assert saved == build()
    for turn in saved["turns"]:
        cited = {int(n) for n in re.findall(r"\[(\d+)\]", turn["answer"])}
        assert cited == {source["n"] for source in turn["sources"]}


async def test_the_sample_document_needs_no_embedding(monkeypatch):
    def fail(*_args):
        raise AssertionError("the model was used")

    monkeypatch.setattr(local_embeddings, "_embed_one", fail)
    vectors = await embed_passages([chunk.text for chunk in chunk_pages(sample_pages())])
    assert all(len(v) == EMBED_DIM and sum(x * x for x in v) == pytest.approx(1) for v in vectors)
