from datetime import UTC, datetime, timedelta

import jwt
import pytest
from httpx import AsyncClient, Response
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from logwarden.auth.tokens import TokenService
from logwarden.users.enums import UserRole
from logwarden.users.models import User
from logwarden.users.schemas import UserResponse

pytestmark = pytest.mark.anyio
ME = "/api/v1/auth/me"


def assert_unauthorized(response: Response):
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"detail": "Invalid or missing access token"}


async def test_me_after_login(client: AsyncClient, user: UserResponse, credentials, session: AsyncSession):
    login = await client.post("/api/v1/auth/login", json=credentials)
    assert login.status_code == 200
    token = login.json()["access_token"]
    response = await client.get(ME, headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert not session.in_transaction()
    body = response.json()
    assert set(body) == {
        "id", "username", "role", "is_active", "created_at", "updated_at", "last_login_at",
    }
    assert body["id"] == str(user.id)
    assert body["username"] == user.username
    assert body["role"] == user.role.value
    assert body["is_active"] is True
    assert body["last_login_at"] is not None


async def test_me_reads_current_profile(
    client: AsyncClient, user: UserResponse, session: AsyncSession, pair,
):
    token = pair["access_token"]
    async with session.begin():
        await session.execute(
            update(User).where(User.id == user.id).values(username="renamed", role=UserRole.ENGINEER)
        )

    response = await client.get(ME, headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert response.json()["username"] == "renamed"
    assert response.json()["role"] == "engineer"
    async with session.begin():
        last_login = await session.scalar(select(User.last_login_at).where(User.id == user.id))
    assert UserResponse.model_validate(response.json()).last_login_at == last_login
    assert not session.in_transaction()


@pytest.mark.parametrize("removed", [False, True], ids=["disabled", "deleted"])
async def test_me_rejects_unavailable_account(
    client: AsyncClient, user: UserResponse, session: AsyncSession, pair, removed,
):
    token = pair["access_token"]
    statement = delete(User) if removed else update(User).values(is_active=False)
    async with session.begin():
        await session.execute(statement.where(User.id == user.id))

    response = await client.get(ME, headers={"Authorization": f"Bearer {token}"})

    assert_unauthorized(response)
    assert not session.in_transaction()


@pytest.mark.parametrize("value", [None, "Basic abc", "Bearer", "Bearer invalid.token"])
async def test_me_requires_bearer_token(client: AsyncClient, value):
    headers = {"Authorization": value} if value else {}
    assert_unauthorized(await client.get(ME, headers=headers))


@pytest.mark.parametrize("reason", ["expired", "wrong_key", "refresh"])
async def test_me_rejects_invalid_access_token(
    client: AsyncClient, user: UserResponse, token_service: TokenService, pair, reason: str,
):
    now = datetime.now(UTC)
    claims = {
        "sub": str(user.id),
        "sid": str(token_service.decode_access_token(pair["access_token"]).session_id),
        "jti": str(token_service.decode_access_token(pair["access_token"]).jti),
        "iat": now - timedelta(minutes=2),
        "exp": now + timedelta(minutes=-1 if reason == "expired" else 10),
        "type": "refresh" if reason == "refresh" else "access",
    }
    key = "b" * 64 if reason == "wrong_key" else token_service.secret_key.get_secret_value()
    token = jwt.encode(claims, key, algorithm="HS256")
    assert_unauthorized(await client.get(ME, headers={"Authorization": f"Bearer {token}"}))


async def test_openapi_declares_auth_schemes(client: AsyncClient):
    schema = (await client.get("/openapi.json")).json()
    assert schema["components"]["securitySchemes"]["BearerAuth"]["scheme"] == "bearer"
    assert schema["paths"][ME]["get"]["security"] == [{"BearerAuth": []}]
    assert schema["paths"]["/api/v1/auth/logout"]["post"]["security"] == [{"BearerAuth": []}]
    assert not schema["paths"]["/api/v1/auth/login"]["post"].get("security")
    assert not schema["paths"]["/api/v1/auth/refresh"]["post"].get("security")


async def test_duplicate_authorization_headers_rejected(client: AsyncClient, pair):
    header = ("Authorization", f"Bearer {pair['access_token']}")
    assert_unauthorized(await client.get(ME, headers=[header, header]))
