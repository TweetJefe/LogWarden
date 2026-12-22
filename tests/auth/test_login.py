import pytest
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from logwarden.auth.dependencies import get_password_service
from logwarden.auth.tokens import TokenService
from logwarden.users.models import User
from logwarden.users.schemas import UserResponse

pytestmark = pytest.mark.anyio


async def test_login_success(
    client: AsyncClient, user: UserResponse, session: AsyncSession, credentials, token_service: TokenService,
):
    response = await client.post("/api/v1/auth/login", json=credentials)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["pragma"] == "no-cache"
    body = response.json()
    assert set(body) == {"access_token", "refresh_token", "token_type", "expires_in"}
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 600
    access = token_service.decode_access_token(body["access_token"])
    refresh = token_service.decode_refresh_token(body["refresh_token"])
    assert access.user_id == refresh.user_id == user.id
    assert access.session_id == refresh.session_id
    assert not session.in_transaction()
    async with session.begin():
        assert await session.scalar(select(User.last_login_at).where(User.id == user.id)) is not None


@pytest.mark.parametrize("reason", ["wrong_password", "unknown_user", "disabled_user"])
async def test_login_rejected(
    client: AsyncClient, user: UserResponse, session: AsyncSession, credentials, reason: str,
):
    data = credentials.copy()
    if reason == "wrong_password":
        data["password"] = "IncorrectPassword123!"
    elif reason == "unknown_user":
        data["username"] = "unknown"
    else:
        async with session.begin():
            await session.execute(update(User).where(User.id == user.id).values(is_active=False))

    response = await client.post("/api/v1/auth/login", json=data)

    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid username or password"}
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["pragma"] == "no-cache"
    assert not session.in_transaction()
    async with session.begin():
        assert await session.scalar(select(User.last_login_at).where(User.id == user.id)) is None


@pytest.mark.parametrize(
    "change",
    [{"is_active": False}, {"username": "renamed"}, {"password_hash": "replaced"}],
    ids=["disabled", "renamed", "password_changed"],
)
async def test_account_changed_during_verification(
    client: AsyncClient, user: UserResponse, session: AsyncSession, credentials, monkeypatch, change,
):
    passwords = get_password_service()
    verify = passwords.verify_password

    async def verify_and_change(password, hashed_password):
        assert not session.in_transaction()
        valid = await verify(password, hashed_password)
        async with session.begin():
            await session.execute(
                update(User).where(User.id == user.id).values(**change)
                .execution_options(synchronize_session=False)
            )
        return valid

    monkeypatch.setattr(passwords, "verify_password", verify_and_change)
    response = await client.post("/api/v1/auth/login", json=credentials)

    assert response.status_code == 401
    assert not session.in_transaction()
    async with session.begin():
        assert await session.scalar(select(User.last_login_at).where(User.id == user.id)) is None


@pytest.mark.parametrize(
    "data",
    [
        {"username": "alex", "password": ""},
        {"password": "private"},
        {"username": "alex", "password": "private", "role": "admin"},
        {"username": "alex", "password": "x" * 129},
        {"username": "Invalid Name", "password": "private"},
    ],
    ids=["empty_password", "missing_username", "extra_field", "long_password", "invalid_username"],
)
async def test_invalid_login_request_does_not_echo_input(client: AsyncClient, data):
    response = await client.post("/api/v1/auth/login", json=data)

    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid login request"}
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["pragma"] == "no-cache"


async def test_other_routes_keep_validation_details(client: AsyncClient, pair):
    response = await client.get(
        "/api/v1/incidents/not-a-uuid", headers={"Authorization": f"Bearer {pair['access_token']}"},
    )

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["path", "incident_id"]
