from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from logwarden.auth.dependencies import get_password_service, get_token_service
from logwarden.auth.tokens import TokenService
from logwarden.db.dependencies import get_session
from logwarden.main import app
from logwarden.users.dependencies import get_user_repository, get_user_service
from logwarden.users.schemas import UserCreate, UserResponse


@pytest.fixture
def credentials() -> dict[str, str]:
    return {"username": "alex", "password": "StrongTestPassword123!"}


@pytest.fixture
def token_service() -> TokenService:
    return TokenService(secret_key=SecretStr("a" * 64), expire_minutes=10)


@pytest.fixture
async def client(monkeypatch, token_service: TokenService) -> AsyncIterator[AsyncClient]:
    monkeypatch.setitem(app.dependency_overrides, get_token_service, lambda: token_service)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest.fixture
async def user(session: AsyncSession, monkeypatch, credentials) -> UserResponse:
    async def override_session():
        yield session

    monkeypatch.setitem(app.dependency_overrides, get_session, override_session)
    service = get_user_service(get_user_repository(session), get_password_service())
    return await service.create_user(UserCreate(**credentials))


@pytest.fixture
async def pair(client: AsyncClient, user: UserResponse, credentials) -> dict:
    response = await client.post("/api/v1/auth/login", json=credentials)
    assert response.status_code == 200
    return response.json()
