import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from logwarden.auth.audit import logger
from logwarden.auth.dependencies import get_password_service
from logwarden.auth.exceptions import LoginRateLimitError
from logwarden.auth.limits import LoginLimiter
from logwarden.auth.models import LoginWindow
from logwarden.db.database import settings

pytestmark = pytest.mark.anyio
LOGIN = "/api/v1/auth/login"


@pytest.fixture
def limits(monkeypatch):
    monkeypatch.setattr(settings, "login_account_limit", 1)
    monkeypatch.setattr(settings, "login_ip_limit", 8)
    monkeypatch.setattr(settings, "login_window_seconds", 60)


async def test_login_limit_precedes_verification_and_expires(
    client, user, credentials, limits, session, monkeypatch,
):
    rejected = await client.post(LOGIN, json={**credentials, "password": "wrong"})
    assert rejected.status_code == 401
    async with session.begin():
        deadlines = set((await session.scalars(select(LoginWindow.expires_at))).all())

    with monkeypatch.context() as patch:
        async def unexpected_verification(**kwargs):
            pytest.fail("A blocked login must not perform password verification")

        patch.setattr(get_password_service(), "verify_password", unexpected_verification)
        blocked = await client.post(LOGIN, json=credentials)
        assert blocked.status_code == 429
        assert blocked.json() == {"detail": "Too many login attempts"}
        assert 1 <= int(blocked.headers["retry-after"]) <= 60
        assert blocked.headers["cache-control"] == "no-store"

    async with session.begin():
        assert set((await session.scalars(select(LoginWindow.expires_at))).all()) == deadlines
        past = datetime.now(UTC) - timedelta(days=1)
        await session.execute(update(LoginWindow).values(expires_at=past))
        session.add(LoginWindow(bucket=b"obsolete", attempts=1, expires_at=past))

    assert (await client.post(LOGIN, json=credentials)).status_code == 200
    async with session.begin():
        assert await session.get(LoginWindow, b"obsolete") is None


async def test_success_releases_account_slot_but_counts_towards_ip(
    client, user, credentials, limits, monkeypatch,
):
    monkeypatch.setattr(settings, "login_ip_limit", 2)
    for _ in range(2):
        assert (await client.post(LOGIN, json=credentials)).status_code == 200
    blocked = await client.post(
        LOGIN, json={**credentials, "username": "other"}, headers={"X-Forwarded-For": "192.0.2.1"},
    )
    assert blocked.status_code == 429


async def test_unknown_account_has_the_same_limit(client, user, credentials, limits):
    data = {**credentials, "username": "unknown"}
    assert (await client.post(LOGIN, json=data)).status_code == 401
    assert (await client.post(LOGIN, json=data)).status_code == 429
    assert (await client.post(LOGIN, json=credentials)).status_code == 200


def make_limiter(session):
    return LoginLimiter(session, key=b"x" * 32, ip_limit=10, account_limit=1, window_seconds=60)


async def test_parallel_reservations_across_connections(auth_sessions):
    async def reserve(host):
        async with auth_sessions() as session:
            limiter = make_limiter(session)
            scope = limiter.scope(host, "account")
            try:
                await limiter.reserve(scope)
            except LoginRateLimitError:
                return False
            return True

    results = await asyncio.gather(reserve("192.0.2.1"), reserve("192.0.2.2"))
    assert sorted(results) == [False, True]


async def test_old_success_cannot_release_a_new_window(session):
    limiter = make_limiter(session)
    scope = limiter.scope("127.0.0.1", "account")
    assert scope == limiter.scope("::ffff:127.0.0.1", "account")
    old = await limiter.reserve(scope)
    async with session.begin():
        await session.execute(update(LoginWindow).values(expires_at=datetime.now(UTC) - timedelta(hours=1)))
    await limiter.reserve(scope)
    async with session.begin():
        await limiter.record_success(scope, old)
    with pytest.raises(LoginRateLimitError):
        await limiter.reserve(scope)


async def test_audit_events_exclude_credentials_and_tokens(client, user, credentials, limits, caplog):
    caplog.set_level(logging.INFO, logger=logger.name)
    login = await client.post(LOGIN, json=credentials)
    assert login.status_code == 200
    pair = login.json()
    headers = {"Authorization": f"Bearer {pair['access_token']}"}
    assert (await client.post("/api/v1/incidents", headers=headers, json={})).status_code == 403
    original = {"refresh_token": pair["refresh_token"]}
    rotated = await client.post("/api/v1/auth/refresh", json=original)
    assert rotated.status_code == 200
    assert (await client.post("/api/v1/auth/refresh", json=original)).status_code == 401
    second = (await client.post(LOGIN, json=credentials)).json()
    headers = {"Authorization": f"Bearer {second['access_token']}"}
    assert (await client.post("/api/v1/auth/logout", headers=headers)).status_code == 204
    assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 401
    assert (await client.post(LOGIN, json={**credentials, "password": "invalid_sample"})).status_code == 401
    assert (await client.post(LOGIN, json=credentials)).status_code == 429
    assert (await client.post(LOGIN, json={"password": "private_sample"})).status_code == 422

    entries = [r.getMessage() for r in caplog.records if r.name == logger.name]
    events = [json.loads(entry) for entry in entries]
    names = {event["event"] for event in events}
    assert {
        "auth.login.success", "auth.login.failed", "auth.login.limited", "auth.login.invalid_request",
        "auth.refresh.success", "auth.refresh.reuse", "auth.logout", "auth.access.rejected",
        "auth.permission.denied",
    } <= names
    assert len({e["account_tag"] for e in events if "account_tag" in e}) == 1
    denied = next(e for e in events if e["event"] == "auth.permission.denied")
    assert denied["user_id"] == str(user.id)
    assert denied["permission"] == "incident:create"
    forbidden = [*credentials.values(), "invalid_sample", "private_sample", "127.0.0.1", "Bearer"]
    for tokens in (pair, rotated.json(), second):
        forbidden.extend([tokens["access_token"], tokens["refresh_token"]])
    for value in forbidden:
        assert value not in "\n".join(entries)
