import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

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
SESSIONS = f"{ME}/sessions"
USERS = "/api/v1/users"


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


@pytest.fixture
async def independent_user(credentials, monkeypatch, auth_sessions):
    async def independent_session():
        async with auth_sessions() as session:
            yield session

    async with auth_sessions() as session:
        service = get_user_service(get_user_repository(session), get_password_service())
        await service.create_user(UserCreate(**credentials))
    monkeypatch.setitem(app.dependency_overrides, get_session, independent_session)


async def test_parallel_rotation(client: AsyncClient, credentials, independent_user):
    pair = (await client.post(LOGIN, json=credentials)).json()
    results = await asyncio.gather(rotate(client, pair), rotate(client, pair))
    assert sorted(r.status_code for r in results) == [200, 401]
    fresh = next(r.json() for r in results if r.status_code == 200)
    assert (await rotate(client, fresh)).status_code == 401
    assert (await client.get(ME, headers=bearer(fresh))).status_code == 401


async def assert_revoked(client, pair):
    assert (await client.get(ME, headers=bearer(pair))).status_code == 401
    assert (await rotate(client, pair)).status_code == 401


async def test_session_routes_require_authentication(client):
    for method, url in [("GET", SESSIONS), ("DELETE", SESSIONS), ("DELETE", f"{SESSIONS}/{uuid4()}")]:
        response = await client.request(method, url)
        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"


async def test_session_list_and_single_revocation(client, credentials, pair, token_service):
    other = (await client.post(LOGIN, json=credentials)).json()
    fresh = (await rotate(client, other)).json()
    current_id = str(token_service.decode_access_token(pair["access_token"]).session_id)
    other_id = str(token_service.decode_access_token(fresh["access_token"]).session_id)
    headers = bearer(pair)

    response = await client.get(SESSIONS, headers=headers)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    rows = response.json()
    assert len(rows) == 2
    assert all(set(row) == {"id", "created_at", "refreshed_at", "expires_at", "is_current"} for row in rows)
    by_id = {row["id"]: row for row in rows}
    assert by_id[current_id]["is_current"] is True
    assert by_id[current_id]["refreshed_at"] is None
    assert by_id[other_id]["is_current"] is False
    assert by_id[other_id]["refreshed_at"] is not None

    for offset in range(3):
        page = await client.get(SESSIONS, headers=headers, params={"limit": 1, "offset": offset})
        assert page.json() == rows[offset:offset + 1]
    for params in ({"limit": 0}, {"limit": 101}, {"offset": -1}):
        assert (await client.get(SESSIONS, headers=headers, params=params)).status_code == 422

    url = f"{SESSIONS}/{other_id}"
    deleted = await client.delete(url, headers=headers)
    assert deleted.status_code == 204
    assert deleted.content == b""
    assert deleted.headers["cache-control"] == "no-store"
    await assert_revoked(client, fresh)
    assert (await client.delete(url, headers=headers)).status_code == 404
    assert (await client.get(SESSIONS, headers=headers)).json() == [by_id[current_id]]
    assert (await client.delete(f"{SESSIONS}/{current_id}", headers=headers)).status_code == 204
    await assert_revoked(client, pair)


async def test_expired_sessions_are_excluded(client, credentials, pair, token_service, session):
    other = (await client.post(LOGIN, json=credentials)).json()
    expired_id = token_service.decode_access_token(other["access_token"]).session_id
    async with session.begin():
        await session.execute(
            update(AuthSession).where(AuthSession.id == expired_id)
            .values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
        )
    rows = (await client.get(SESSIONS, headers=bearer(pair))).json()
    assert len(rows) == 1 and rows[0]["is_current"]
    assert (await client.delete(f"{SESSIONS}/{expired_id}", headers=bearer(pair))).status_code == 404


async def test_revoke_all_my_sessions_includes_current(client, credentials, pair):
    other = (await client.post(LOGIN, json=credentials)).json()
    response = await client.delete(SESSIONS, headers=bearer(pair))
    assert response.status_code == 204
    await assert_revoked(client, pair)
    await assert_revoked(client, other)
    assert (await client.post(LOGIN, json=credentials)).status_code == 200


async def test_admin_session_management_is_scoped_to_user(client, admin_headers, user, token_service):
    member = {"username": "member", "password": "SessionTestPassword!"}
    created = (await client.post(USERS, headers=admin_headers, json=member)).json()
    url = f"{USERS}/{created['id']}/sessions"
    first = (await client.post(LOGIN, json=member)).json()
    second = (await client.post(LOGIN, json=member)).json()
    own = (await client.get(SESSIONS, headers=admin_headers)).json()
    rows = (await client.get(url, headers=admin_headers)).json()
    assert len(rows) == 2 and not any(row["is_current"] for row in rows)
    assert len(own) == 1 and own[0]["is_current"]
    assert (await client.get(url, headers=admin_headers, params={"limit": 1})).json() == rows[:1]
    first_id = str(token_service.decode_access_token(first["access_token"]).session_id)
    assert first_id in {row["id"] for row in rows}

    for path, headers in (
        (f"{SESSIONS}/{own[0]['id']}", bearer(first)),
        (f"{USERS}/{user.id}/sessions/{first_id}", admin_headers),
        (f"{url}/{own[0]['id']}", admin_headers),
        (f"{SESSIONS}/{uuid4()}", bearer(first)),
    ):
        rejected = await client.delete(path, headers=headers)
        assert rejected.status_code == 404
        assert rejected.json() == {"detail": "Active session not found"}

    assert (await client.delete(f"{url}/{first_id}", headers=admin_headers)).status_code == 204
    await assert_revoked(client, first)
    assert (await client.get(ME, headers=bearer(second))).status_code == 200
    assert (await client.delete(url, headers=admin_headers)).status_code == 204
    await assert_revoked(client, second)
    assert (await client.get(url, headers=admin_headers)).json() == []
    assert (await client.delete(url, headers=admin_headers)).status_code == 204
    assert (await client.get(SESSIONS, headers=admin_headers)).json() == own


async def test_admin_session_operations_require_existing_user(client, admin_headers):
    url = f"{USERS}/{uuid4()}/sessions"
    for method, path in [("GET", url), ("DELETE", url), ("DELETE", f"{url}/{uuid4()}")]:
        response = await client.request(method, path, headers=admin_headers)
        assert response.status_code == 404
        assert response.json() == {"detail": "User not found"}


async def test_concurrent_refresh_cannot_restore_revoked_session(
    client, credentials, independent_user, token_service,
):
    current = (await client.post(LOGIN, json=credentials)).json()
    other = (await client.post(LOGIN, json=credentials)).json()
    other_id = token_service.decode_access_token(other["access_token"]).session_id
    async with asyncio.timeout(10):
        revoked, refreshed = await asyncio.gather(
            client.delete(f"{SESSIONS}/{other_id}", headers=bearer(current)),
            rotate(client, other),
        )
    assert revoked.status_code == 204
    assert refreshed.status_code in (200, 401)
    if refreshed.status_code == 200:
        await assert_revoked(client, refreshed.json())
    await assert_revoked(client, other)
    assert (await client.get(ME, headers=bearer(current))).status_code == 200
