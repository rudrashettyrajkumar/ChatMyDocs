"""`/auth` routes: register → login → me happy path, plus the rejections
(duplicate email 409, wrong password 401, bad token 401) and validation.

The user store is faked in-memory (hashes, strings, HSET/SET pipeline) so the
real hashing + JWT code runs end to end without touching Upstash.
"""

from __future__ import annotations

import pytest


class FakeUserRedis:
    """Enough of Upstash for the user store: hashes, string keys, pipeline."""

    def __init__(self) -> None:
        self.hashes: dict[str, dict[str, str]] = {}
        self.strings: dict[str, str] = {}

    async def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    async def hsetnx(self, key, field, value):
        record = self.hashes.setdefault(key, {})
        if field in record:
            return 0
        record[field] = str(value)
        return 1

    async def delete(self, key):
        return int(self.hashes.pop(key, None) is not None)

    async def get(self, key):
        return self.strings.get(key)

    async def pipeline(self, *commands):
        results = []
        for name, key, *args in commands:
            if name == "HSET":
                self.hashes.setdefault(key, {}).update(
                    {k: str(v) for k, v in zip(args[0::2], args[1::2], strict=True)}
                )
                results.append(len(args) // 2)
            elif name == "SET":
                self.strings[key] = str(args[0])
                results.append("OK")
            else:
                raise AssertionError(f"unexpected pipeline command: {name}")
        return results


@pytest.fixture
def fake_users(monkeypatch):
    redis = FakeUserRedis()
    monkeypatch.setattr("backend.services.users.get_redis", lambda: redis)
    return redis


def test_register_then_me(client, fake_users):
    resp = client.post(
        "/auth/register",
        json={"email": "Alice@Example.com", "password": "hunter2hunter", "name": "Alice"},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["user"]["email"] == "alice@example.com"  # normalized
    assert body["user"]["name"] == "Alice"
    token = body["access_token"]

    me = client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["email"] == "alice@example.com"


def test_register_duplicate_email_is_409(client, fake_users):
    payload = {"email": "dup@example.com", "password": "longenough1"}
    assert client.post("/auth/register", json=payload).status_code == 201
    resp = client.post("/auth/register", json=payload)
    assert resp.status_code == 409


def test_login_success_and_wrong_password(client, fake_users):
    client.post("/auth/register", json={"email": "bob@example.com", "password": "correct-pass-1"})

    ok = client.post("/auth/login", json={"email": "bob@example.com", "password": "correct-pass-1"})
    assert ok.status_code == 200
    assert ok.json()["user"]["email"] == "bob@example.com"

    bad = client.post("/auth/login", json={"email": "bob@example.com", "password": "wrong-pass-1"})
    assert bad.status_code == 401


def test_login_unknown_email_is_401(client, fake_users):
    resp = client.post(
        "/auth/login", json={"email": "nobody@example.com", "password": "whatever12"}
    )
    assert resp.status_code == 401


def test_me_requires_valid_token(client, fake_users):
    assert client.get("/auth/me").status_code == 401
    assert client.get("/auth/me", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_register_rejects_bad_email_and_short_password(client, fake_users):
    assert client.post(
        "/auth/register", json={"email": "not-an-email", "password": "longenough1"}
    ).status_code == 422
    assert client.post(
        "/auth/register", json={"email": "ok@example.com", "password": "short"}
    ).status_code == 422


def test_failed_sign_up_does_not_block_the_email(client, fake_users, monkeypatch):
    """The email is claimed first; if saving then fails, the claim is undone."""
    working = fake_users.pipeline
    payload = {"email": "retry@example.com", "password": "longenough1"}

    async def broken(*commands):
        raise ConnectionError("store went away")

    fake_users.pipeline = broken
    assert client.post("/auth/register", json=payload).status_code == 503
    fake_users.pipeline = working
    assert client.post("/auth/register", json=payload).status_code == 201


def test_repeated_logins_from_one_address_are_stopped(client, fake_users, monkeypatch):
    from backend.utils.config import get_settings

    monkeypatch.setenv("RATE_LOGIN_PER_IP_15MIN", "3")
    get_settings.cache_clear()
    codes = [
        client.post(
            "/auth/login",
            json={"email": f"u{i}@example.com", "password": "wrong-pass-1"},
            headers={"X-Forwarded-For": f"9.9.9.{i}"},  # forging it must not help
        ).status_code
        for i in range(5)
    ]
    assert codes == [401, 401, 401, 429, 429]


def test_guessing_one_account_from_many_addresses_is_stopped(client, fake_users, monkeypatch):
    from backend.utils.config import get_settings

    monkeypatch.setenv("CLIENT_IP_HEADER", "X-Real-IP")
    monkeypatch.setenv("RATE_LOGIN_PER_EMAIL_HOUR", "2")
    get_settings.cache_clear()
    codes = [
        client.post(
            "/auth/login",
            json={"email": "victim@example.com", "password": "wrong-pass-1"},
            headers={"X-Real-IP": f"203.0.113.{i}"},
        ).status_code
        for i in range(4)
    ]
    assert codes == [401, 401, 429, 429]
