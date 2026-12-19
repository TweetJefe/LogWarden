import os
from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from logwarden.auth.dependencies import get_password_service, get_token_service
from logwarden.audit.models import AuditEvent
from logwarden.auth.models import AuthSession, LoginWindow
from logwarden.auth.tokens import TokenService
from logwarden.db.dependencies import get_session
from logwarden.main import app
from logwarden.users.dependencies import get_user_repository, get_user_service
from logwarden.users.enums import UserRole
from logwarden.users.models import User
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


@pytest.fixture
async def admin_headers(pair, user, session: AsyncSession) -> dict[str, str]:
    async with session.begin():
        await session.execute(update(User).where(User.id == user.id).values(role=UserRole.ADMIN))
    return {"Authorization": f"Bearer {pair['access_token']}"}


@pytest.fixture
async def auth_sessions():
    url = os.getenv("LOGWARDEN_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set LOGWARDEN_TEST_DATABASE_URL to run with independent PostgreSQL connections")

    schema = "test_auth_" + uuid4().hex
    engine = create_async_engine(url, connect_args={"options": f"-csearch_path={schema},pg_catalog"})
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    try:
        async with engine.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
            await conn.run_sync(User.__table__.create)
            await conn.run_sync(AuthSession.__table__.create)
            await conn.run_sync(LoginWindow.__table__.create)
            await conn.run_sync(AuditEvent.__table__.create)
        yield sessions
    finally:
        try:
            async with engine.begin() as conn:
                await conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        finally:
            await engine.dispose()
