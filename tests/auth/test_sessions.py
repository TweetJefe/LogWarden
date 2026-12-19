import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from logwarden.auth.dependencies import get_password_service
from logwarden.auth.models import AuthSession
from logwarden.auth.tokens import TokenService
from logwarden.db.dependencies import get_session
from logwarden.main import app
from logwarden.users.dependencies import get_user_repository, get_user_service
from logwarden.users.models import User
from logwarden.users.schemas import UserCreate

pytestmark = pytest.mark.anyio
LOGIN = "/api/v1/auth/login"
REFRESH = "/api/v1/auth/refresh"
LOGOUT = "/api/v1/auth/logout"
ME = "/api/v1/auth/me"


def bearer(pair):
    return {"Authorization": f"Bearer {pair['access_token']}"}


async def rotate(client, pair):
    return await client.post(REFRESH, json={"refresh_token": pair["refresh_token"]})


async def test_rotation_keeps_deadline_and_login_time(
    client: AsyncClient, session: AsyncSession, pair, token_service: TokenService,
):
    first = token_service.decode_refresh_token(pair["refresh_token"])
    async with session.begin():
        deadline = await session.scalar(select(AuthSession.expires_at))
        last_login = await session.scalar(select(User.last_login_at))

    response = await rotate(client, pair)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    fresh = response.json()
    assert fresh["access_token"] != pair["access_token"]
    assert fresh["refresh_token"] != pair["refresh_token"]
    second = token_service.decode_refresh_token(fresh["refresh_token"])
    assert second.session_id == first.session_id
    assert second.jti != first.jti
    assert not session.in_transaction()
    async with session.begin():
        stored = (await session.scalars(select(AuthSession))).one()
        assert stored.refresh_jti == second.jti
        assert stored.expires_at == deadline
        assert stored.refreshed_at is not None
        assert stored.revoked_at is None
        assert await session.scalar(select(User.last_login_at)) == last_login

    assert (await client.get(ME, headers=bearer(fresh))).status_code == 200
    assert (await rotate(client, fresh)).status_code == 200


async def test_reuse_revokes_only_that_session(client: AsyncClient, pair, credentials):
    other = (await client.post(LOGIN, json=credentials)).json()
    fresh = (await rotate(client, pair)).json()
    assert (await rotate(client, pair)).status_code == 401
    assert (await rotate(client, fresh)).status_code == 401
    assert (await client.get(ME, headers=bearer(fresh))).status_code == 401
    assert (await client.get(ME, headers=bearer(other))).status_code == 200
    assert (await rotate(client, other)).status_code == 200


async def test_logout_revokes_all_tokens_of_one_login(client: AsyncClient, pair, credentials):
    other = (await client.post(LOGIN, json=credentials)).json()
    fresh = (await rotate(client, pair)).json()
    response = await client.post(LOGOUT, headers=bearer(fresh))
    assert response.status_code == 204
    assert response.content == b""
    for tokens in (pair, fresh):
        assert (await client.get(ME, headers=bearer(tokens))).status_code == 401
    assert (await rotate(client, fresh)).status_code == 401
    assert (await client.post(LOGOUT, headers=bearer(fresh))).status_code == 401
    assert (await client.get(ME, headers=bearer(other))).status_code == 200


async def test_token_types_are_not_interchangeable(client: AsyncClient, pair):
    response = await client.post(REFRESH, json={"refresh_token": pair["access_token"]})
    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid or expired refresh token"}
    assert (await client.post(LOGOUT)).status_code == 401
    wrong = {"Authorization": f"Bearer {pair['refresh_token']}"}
    assert (await client.post(LOGOUT, headers=wrong)).status_code == 401
    assert (await client.get(ME, headers=wrong)).status_code == 401
    assert (await rotate(client, pair)).status_code == 200


@pytest.mark.parametrize("reason", ["expired", "disabled", "deleted"])
async def test_session_no_longer_active(client: AsyncClient, pair, session: AsyncSession, reason):
    async with session.begin():
        if reason == "expired":
            await session.execute(update(AuthSession).values(expires_at=datetime.now(UTC) - timedelta(hours=1)))
        elif reason == "disabled":
            await session.execute(update(User).values(is_active=False))
        else:
            await session.execute(delete(User))
            assert await session.scalar(select(AuthSession)) is None

    assert (await client.get(ME, headers=bearer(pair))).status_code == 401
    assert (await rotate(client, pair)).status_code == 401
    assert not session.in_transaction()


@pytest.mark.parametrize("body", [{}, {"refresh_token": ""}, {"refresh_token": "x" * 4097},
                                  {"refresh_token": "private", "extra": "private"}])
async def test_refresh_validation_does_not_echo_input(client: AsyncClient, body):
    response = await client.post(REFRESH, json=body)
    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid refresh request"}
    assert response.headers["cache-control"] == "no-store"


async def test_parallel_rotation(client: AsyncClient, credentials, monkeypatch):
    url = os.getenv("LOGWARDEN_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set LOGWARDEN_TEST_DATABASE_URL to run with independent PostgreSQL connections")

    schema = "test_rotation_" + uuid4().hex
    engine = create_async_engine(url, connect_args={"options": f"-csearch_path={schema},pg_catalog"})
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def independent_session():
        async with sessions() as session:
            yield session

    try:
        async with engine.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
            await conn.run_sync(User.__table__.create)
            await conn.run_sync(AuthSession.__table__.create)
        async with sessions() as session:
            service = get_user_service(get_user_repository(session), get_password_service())
            await service.create_user(UserCreate(**credentials))

        monkeypatch.setitem(app.dependency_overrides, get_session, independent_session)
        pair = (await client.post(LOGIN, json=credentials)).json()
        results = await asyncio.gather(rotate(client, pair), rotate(client, pair))
        assert sorted(r.status_code for r in results) == [200, 401]
        fresh = next(r.json() for r in results if r.status_code == 200)
        assert (await rotate(client, fresh)).status_code == 401
        assert (await client.get(ME, headers=bearer(fresh))).status_code == 401
    finally:
        try:
            async with engine.begin() as conn:
                await conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        finally:
            await engine.dispose()
