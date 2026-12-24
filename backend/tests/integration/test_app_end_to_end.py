"""The whole app with nothing mocked in-process (see `stand_in.py`).

The unit tests replaced the LLM router, so they stayed green while half of all
answers failed in reality. These run the real libraries.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from qdrant_client import AsyncQdrantClient

from backend.tests.integration.stand_in import ANSWER, StandIn
from backend.utils import embeddings, llm_router, qdrant_client, redis_client
from backend.utils.config import get_settings

_PASSWORD = "password123"
_POLICY = "Customers may request refunds within thirty days of purchase. " * 8


_POSTGRES = os.environ.get("TEST_DATABASE_URL")
_both_stores = pytest.mark.parametrize(
    "world",
    [
        "qdrant",
        pytest.param(
            "pgvector", marks=pytest.mark.skipif(not _POSTGRES, reason="no TEST_DATABASE_URL")
        ),
    ],
    indirect=True,
)


@pytest.fixture
def world(request, monkeypatch):
    remote = StandIn()
    monkeypatch.setenv("VECTOR_STORE", getattr(request, "param", "qdrant"))
    if _POSTGRES:
        monkeypatch.setenv("DATABASE_URL", _POSTGRES)
    monkeypatch.setenv("UPSTASH_URL", remote.url)
    get_settings.cache_clear()
    monkeypatch.setattr(embeddings, "_OPENROUTER_BASE", f"{remote.url}/v1")
    monkeypatch.setattr(qdrant_client, "_client", AsyncQdrantClient(":memory:"))
    monkeypatch.setattr(redis_client, "_redis", None)
    monkeypatch.setattr(llm_router, "_router", None)
    monkeypatch.setattr(llm_router, "_semaphore", None)

    real_model_list = llm_router._build_model_list

    def local_model_list(settings):
        models = real_model_list(settings)
        for model in models:
            model["litellm_params"]["api_base"] = f"{remote.url}/v1"
        return models

    monkeypatch.setattr(llm_router, "_build_model_list", local_model_list)

    from backend.main import create_app

    with TestClient(create_app()) as client:
        client.remote = remote
        yield client
    remote.close()


def _pdf(*pages: str, password: str | None = None) -> bytes:
    import fitz

    doc = fitz.open()
    for text in pages:
        page = doc.new_page()
        page.insert_textbox(fitz.Rect(50, 50, 550, 750), text)
    if password:
        return doc.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, user_pw=password)
    return doc.tobytes()


def _sign_up(client, email: str) -> dict[str, str]:
    resp = client.post("/auth/register", json={"email": email, "password": _PASSWORD})
    assert resp.status_code == 201, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _upload(client, headers, data: bytes):
    files = {"file": ("policy.pdf", data, "application/pdf")}
    return client.post("/documents", headers=headers, files=files)


def _ask(client, headers, question="When can customers request refunds?") -> dict:
    resp = client.post("/chat/stream", headers=headers, json={"question": question})
    assert resp.status_code == 200, resp.text
    events = []
    for block in resp.text.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "data" in fields:
            events.append((fields.get("event", "message"), json.loads(fields["data"])))
    return {"text": resp.text, "events": events, "last": events[-1][0]}


def _sources(answer: dict) -> list[dict]:
    return next(data["sources"] for name, data in answer["events"] if name == "sources")


@_both_stores
def test_upload_ask_cite_and_delete(world):
    alice = _sign_up(world, "alice@example.com")
    uploaded = _upload(world, alice, _pdf(_POLICY))
    assert '"stage": "ready"' in uploaded.text

    answer = _ask(world, alice)
    assert answer["last"] == "done"
    assert "thirty" in answer["text"]
    assert [s["n"] for s in _sources(answer) if s["cited"]] == [1]
    assert "refunds within thirty days" in _sources(answer)[0]["snippet"]

    # Another account sees neither the document nor its text.
    bob = _sign_up(world, "bob@example.com")
    assert world.get("/documents", headers=bob).json() == []
    document = world.get("/documents", headers=alice).json()[0]
    assert world.delete(f"/documents/{document['doc_id']}", headers=bob).status_code == 404
    _upload(world, bob, _pdf("Unrelated text about oak desks and chairs. " * 10))
    assert "refunds within" not in json.dumps(_sources(_ask(world, bob)))

    assert world.delete(f"/documents/{document['doc_id']}", headers=alice).status_code == 200
    assert world.get("/documents", headers=alice).json() == []


def test_healthy_primary_serves_every_answer(world):
    """Regression: both models shared one group, so LiteLLM load-balanced and sent
    a large share of normal traffic to the fallback, where streams then failed."""
    primary = get_settings().ANSWERER_MODEL.removeprefix("openrouter/")

    async def ask_many():
        messages = [{"role": "user", "content": "hi"}]
        return [
            "".join([t async for t in llm_router.stream("answerer", messages)]) for _ in range(20)
        ]

    assert asyncio.run(ask_many()) == [ANSWER] * 20
    assert set(world.remote.models_called) == {primary}


def test_fallback_answers_when_the_primary_is_down(world):
    settings = get_settings()
    world.remote.failing = {
        settings.ANSWERER_MODEL.removeprefix("openrouter/"),
        settings.REWRITER_MODEL.removeprefix("openrouter/"),
    }
    alice = _sign_up(world, "alice@example.com")
    _upload(world, alice, _pdf(_POLICY))
    for _ in range(3):
        answer = _ask(world, alice)
        assert answer["last"] == "done"
        assert any(source["cited"] for source in _sources(answer))
    fallback_calls = [r for r in world.remote.chat_requests if r["model"] == "openai/gpt-oss-120b"]
    assert len(fallback_calls) == 6  # one rewrite and one answer per question
    assert {call["reasoning_effort"] for call in fallback_calls} == {"low"}


def test_both_providers_down_ends_in_an_error_event_not_a_hang(world):
    alice = _sign_up(world, "alice@example.com")
    _upload(world, alice, _pdf(_POLICY))
    settings = get_settings()
    world.remote.failing = {"openai/gpt-oss-120b"} | {
        m.removeprefix("openrouter/") for m in (settings.ANSWERER_MODEL, settings.REWRITER_MODEL)
    }
    assert _ask(world, alice)["last"] == "error"


def test_parallel_uploads_cannot_exceed_the_document_limit(world):
    alice = _sign_up(world, "alice@example.com")
    data = _pdf(_POLICY)
    with ThreadPoolExecutor(6) as pool:
        responses = pool.map(lambda _: _upload(world, alice, data), range(6))
        codes = sorted(resp.status_code for resp in responses)
    limit = get_settings().MAX_DOCS_PER_SESSION
    assert len(world.get("/documents", headers=alice).json()) == limit
    assert codes == [200] * limit + [400] * (6 - limit)
    # A deleted document frees its slot, and nothing stays reserved.
    first = world.get("/documents", headers=alice).json()[0]["doc_id"]
    world.delete(f"/documents/{first}", headers=alice)
    assert _upload(world, alice, data).status_code == 200


def test_parallel_questions_cannot_exceed_the_daily_limit(world, monkeypatch):
    monkeypatch.setenv("MAX_QUESTIONS_PER_DAY", "3")
    get_settings.cache_clear()
    alice = _sign_up(world, "alice@example.com")

    def ask(_):
        return world.post("/chat/stream", headers=alice, json={"question": "hi"}).status_code

    with ThreadPoolExecutor(8) as pool:
        assert sorted(pool.map(ask, range(8))) == [200] * 3 + [429] * 5


def test_simultaneous_sign_ups_with_one_email_create_one_account(world):
    def register(i):
        body = {"email": "same@example.com", "password": f"password-{i}"}
        return i, world.post("/auth/register", json=body).status_code

    with ThreadPoolExecutor(5) as pool:
        results = list(pool.map(register, range(5)))
    assert sorted(code for _, code in results) == [201, 409, 409, 409, 409]
    winner = next(i for i, code in results if code == 201)
    login = {"email": "same@example.com", "password": f"password-{winner}"}
    assert world.post("/auth/login", json=login).status_code == 200


def test_requests_stay_fast_while_passwords_are_hashed(world):
    """Regression: PBKDF2 ran on the event loop, so logins froze open streams."""
    login = {"email": "nobody@example.com", "password": _PASSWORD}
    started = time.perf_counter()
    world.post("/auth/login", json=login)
    one_login = time.perf_counter() - started

    logins = [
        threading.Thread(target=world.post, args=("/auth/login",), kwargs={"json": login})
        for _ in range(4)
    ]
    for thread in logins:
        thread.start()
    waits = []
    while any(thread.is_alive() for thread in logins):
        started = time.perf_counter()
        world.get("/documents")  # 401: no I/O, so it measures only the event loop
        waits.append(time.perf_counter() - started)
    # On the event loop, the first request would wait for all the hashing.
    assert len(waits) > 5
    assert sorted(waits)[len(waits) // 2] < one_login / 4


@pytest.mark.parametrize(
    ("data", "status", "error"),
    [
        (_pdf("short"), 422, "scanned_pdf"),
        (_pdf(_POLICY, password="secret"), 422, "encrypted_pdf"),
        (b"%PDF-1.7 broken", 400, "malformed_pdf"),
        (b"not a pdf", 400, "invalid_file"),
    ],
    ids=["scanned", "encrypted", "damaged", "not-a-pdf"],
)
def test_bad_files_are_refused_and_free_their_slot(world, data, status, error):
    alice = _sign_up(world, "alice@example.com")
    for _ in range(4):  # one more than MAX_DOCS_PER_SESSION
        resp = _upload(world, alice, data)
        assert (resp.status_code, resp.json()["error"]) == (status, error)
