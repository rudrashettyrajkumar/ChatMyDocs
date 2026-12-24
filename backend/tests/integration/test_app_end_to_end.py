"""The whole app with nothing mocked in-process (see `stand_in.py`)."""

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

from backend.tests.conftest import AI, AI_KEY
from backend.tests.integration.stand_in import StandIn
from backend.utils import embeddings, llm_router, qdrant_client, redis_client
from backend.utils.ai import BASE_URLS, CATALOG, EMBED_MODELS, AIError, demo_ai, own_ai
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
    for provider in BASE_URLS:
        monkeypatch.setitem(BASE_URLS, provider, f"{remote.url}/v1")
    monkeypatch.setattr(qdrant_client, "_client", AsyncQdrantClient(":memory:"))
    monkeypatch.setattr(redis_client, "_redis", None)
    monkeypatch.setattr(llm_router, "_semaphore", None)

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
    return {"Authorization": f"Bearer {resp.json()['access_token']}", "X-AI-Key": AI_KEY}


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


def test_the_visitor_chooses_the_models_and_pays_with_their_own_key(world):
    chosen = {"X-AI-Model": "openai/gpt-oss-120b", "X-AI-Embed-Model": EMBED_MODELS[1]}
    alice = _sign_up(world, "alice@example.com") | chosen
    _upload(world, alice, _pdf(_POLICY))
    assert _ask(world, alice)["last"] == "done"
    assert world.remote.models_called == ["openai/gpt-oss-120b"] * 2  # rewrite, answer
    assert world.remote.chat_requests[-1]["reasoning"] == {"effort": "low"}
    assert world.remote.chat_requests[-1]["max_tokens"] == get_settings().MAX_ANSWER_TOKENS
    assert {key for _, key in world.remote.calls} == {AI_KEY}


@_both_stores
def test_changing_the_search_model_keeps_older_documents_searchable(world):
    alice = _sign_up(world, "alice@example.com")
    first, second = ({**alice, "X-AI-Embed-Model": model} for model in EMBED_MODELS[:2])
    _upload(world, first, _pdf(_POLICY))
    _upload(world, second, _pdf("Oak desks are delivered within nine days. " * 8))
    passages = json.dumps(_sources(_ask(world, second)))
    assert "refunds within thirty days" in passages
    assert "Oak desks" in passages


def _demo(headers: dict[str, str]) -> dict[str, str]:
    return {k: v for k, v in headers.items() if k != "X-AI-Key"}


def test_demo_uses_the_server_keys_with_free_models_only(world):
    guest = _demo(_sign_up(world, "guest@example.com"))
    assert '"stage": "ready"' in _upload(world, guest, _pdf(_POLICY)).text
    answer = _ask(world, guest)
    assert answer["last"] == "done"
    assert any(source["cited"] for source in _sources(answer))
    settings = get_settings()
    assert world.remote.calls == [
        ("nvidia/nemotron-3.5-embed-1b:free", settings.OPENROUTER_API_KEY),
        ("openai/gpt-oss-20b", settings.GROQ_API_KEY),
        ("nvidia/nemotron-3.5-embed-1b:free", settings.OPENROUTER_API_KEY),
        ("openai/gpt-oss-120b", settings.GROQ_API_KEY),
    ]


def test_demo_moves_to_the_next_free_model(world):
    guest = _demo(_sign_up(world, "guest@example.com"))
    _upload(world, guest, _pdf(_POLICY))
    world.remote.failing = {"openai/gpt-oss-20b": 429, "openai/gpt-oss-120b": 429}
    assert _ask(world, guest)["last"] == "done"
    assert world.remote.calls[-1][0] == "google/gemma-4-31b-it:free"
    world.remote.failing["google/gemma-4-31b-it:free"] = 429
    assert _ask(world, guest)["events"][-1][1]["code"] == "demo_busy"


@pytest.mark.parametrize("model", ["google/gemini-3-flash-preview", "openai/gpt-oss-120b"])
def test_a_server_key_cannot_pay_for_a_model(world, model):
    """Even when every check before it is bypassed, nothing leaves the server."""
    ai = own_ai(get_settings().OPENROUTER_API_KEY, model, "google/gemini-embedding-001")
    for call in (llm_router.complete("rewriter", [], ai), embeddings.embed(["text"], ai)):
        with pytest.raises(AIError) as refused:
            asyncio.run(call)
        assert refused.value.code == "demo_off"
    assert world.remote.calls == []


def test_demo_cap_counts_everyone_and_own_keys_are_not_affected(world, monkeypatch):
    monkeypatch.setenv("DEMO_CHAT_DAILY", "2")  # one question
    get_settings.cache_clear()
    alice, bob = _sign_up(world, "alice@example.com"), _sign_up(world, "bob@example.com")
    for who in (alice, bob):
        _upload(world, _demo(who), _pdf(_POLICY))
    assert _ask(world, _demo(alice))["last"] == "done"
    refused = _ask(world, _demo(bob))["events"][-1]
    assert refused[0] == "error" and refused[1]["code"] == "demo_limit"
    assert "own OpenRouter key" in refused[1]["detail"]
    assert "prepared sample" in refused[1]["detail"]
    assert _ask(world, bob)["last"] == "done"


def test_demo_limits_per_visitor(world, monkeypatch):
    monkeypatch.setenv("DEMO_QUESTIONS_PER_IP_DAY", "1")
    monkeypatch.setenv("DEMO_UPLOADS_PER_IP_DAY", "2")
    get_settings.cache_clear()
    # A new account is not a new visitor.
    alice = _demo(_sign_up(world, "alice@example.com"))
    bob = _demo(_sign_up(world, "bob@example.com"))
    uploads = [_upload(world, who, _pdf(_POLICY)) for who in (alice, bob, bob)]
    assert [r.status_code for r in uploads] == [200, 200, 429]
    assert uploads[-1].json()["error"] == "demo_limit"
    body = {"question": "When can customers request refunds?"}
    asked = [world.post("/chat/stream", headers=who, json=body) for who in (alice, bob)]
    assert [r.status_code for r in asked] == [200, 429]


def test_a_document_of_a_paid_model_needs_the_own_key_again(world):
    alice = _sign_up(world, "alice@example.com") | {"X-AI-Embed-Model": EMBED_MODELS[1]}
    _upload(world, alice, _pdf(_POLICY))
    assert _ask(world, _demo(alice))["events"][-1][1]["code"] == "own_key_needed"
    assert _ask(world, alice)["last"] == "done"


def test_a_wrong_key_is_refused_and_never_replaced_by_the_demo(world):
    signed_in = _sign_up(world, "alice@example.com")
    wrong = signed_in | {"X-AI-Key": "sk-proj-abcdefgh1234"}
    body = {"question": "hi"}
    for resp in (
        _upload(world, wrong, _pdf(_POLICY)),
        world.post("/chat/stream", headers=wrong, json=body),
    ):
        assert (resp.status_code, resp.json()["error"]) == (400, "invalid_key")
        assert "sk-proj" not in resp.text
    unknown = signed_in | {"X-AI-Embed-Model": "vendor/1536-dimensions"}
    assert _upload(world, unknown, _pdf(_POLICY)).json()["error"] == "invalid_model"
    assert world.remote.calls == []


def test_without_server_keys_the_demo_is_off(world, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY")
    get_settings.cache_clear()
    alice = _sign_up(world, "alice@example.com")
    assert _upload(world, _demo(alice), _pdf(_POLICY)).json()["error"] == "demo_off"
    assert '"stage": "ready"' in _upload(world, alice, _pdf(_POLICY)).text


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "invalid_key"),
        (402, "no_credit"),
        (404, "model_unavailable"),
        (429, "rate_limited"),
        (503, "provider_down"),
    ],
)
def test_a_failing_key_or_model_is_explained(world, status, code):
    alice = _sign_up(world, "alice@example.com")
    _upload(world, alice, _pdf(_POLICY))
    remote = world.remote
    chat, search = CATALOG["chat"][0]["id"], EMBED_MODELS[0]
    for broken in (chat, search):
        remote.failing = {broken: status}
        answer = _ask(world, alice)
        assert answer["events"][-1][0] == "error"
        assert answer["events"][-1][1]["code"] == code
    # Uploading fails with the same explanation, and leaves nothing behind.
    refused = _upload(world, alice, _pdf(_POLICY)).text
    assert f'"code": "{code}"' in refused
    assert len(world.get("/documents", headers=alice).json()) == 1


@_both_stores
def test_keys_never_reach_logs_storage_or_replies(world, caplog):
    caplog.set_level("DEBUG")
    alice = _sign_up(world, "alice@example.com")
    guest = _demo(alice)  # the server's keys must not leak either
    said = [_upload(world, alice, _pdf(_POLICY)).text, _ask(world, alice)["text"]]
    for status in (400, 401, 402, 429, 500):
        for broken in (CATALOG["chat"][0]["id"], EMBED_MODELS[0]):
            world.remote.failing = {broken: status}  # the stand-in repeats the key
            for who in (alice, guest):
                said += [_ask(world, who)["text"], _upload(world, who, _pdf(_POLICY)).text]
    said.append(world.get("/documents", headers=alice).text)
    assert {key for _, key in world.remote.calls} > {AI_KEY}  # they were used
    records = "".join(str(vars(record)) for record in caplog.records)
    assert len(caplog.records) > 20
    for place in ("".join(said), records, caplog.text, json.dumps(world.remote.redis)):
        assert "SECRET" not in place
    if get_settings().VECTOR_STORE == "pgvector":
        rows = asyncio.run(_all_rows())
        assert rows and "SECRET" not in rows
    assert "SECRET" not in repr(AI) + repr(demo_ai())


async def _all_rows() -> str:
    import asyncpg

    connection = await asyncpg.connect(_POSTGRES)
    try:
        return str([tuple(r) for r in await connection.fetch("SELECT * FROM docchat_chunks")])
    finally:
        await connection.close()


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
