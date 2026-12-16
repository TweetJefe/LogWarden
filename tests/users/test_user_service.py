import asyncio
import os
import sys
from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from logwarden.auth.dependencies import get_password_service
from logwarden.users.dependencies import get_user_repository, get_user_service
from logwarden.users.exceptions import UsernameTakenError, UserNotFoundError
from logwarden.users.models import User
from logwarden.users.schemas import UserCreate, UserResponse, UserUpdate
from logwarden.users.service import UserService

pytestmark = pytest.mark.anyio
TEST_PASSWORD = "Test password for users!"


@pytest.fixture
def anyio_backend():
    # Psycopg needs a selector event loop on Windows.
    if sys.platform == "win32":
        return "asyncio", {"loop_factory": asyncio.SelectorEventLoop}
    return "asyncio"


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    url = os.getenv("LOGWARDEN_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set LOGWARDEN_TEST_DATABASE_URL to run the PostgreSQL user tests")

    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            # Closing the connection rolls back the private schema and all its data.
            schema = "test_users_" + uuid4().hex
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
            await conn.execute(text(f"SET LOCAL search_path TO {schema}, pg_catalog"))
            await conn.run_sync(User.__table__.create)
            async with AsyncSession(
                bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False,
            ) as session:
                yield session
    finally:
        await engine.dispose()


@pytest.fixture
def service(session: AsyncSession) -> UserService:
    return get_user_service(get_user_repository(session), get_password_service())


@pytest.fixture
async def alice(service: UserService) -> UserResponse:
    return await service.create_user(UserCreate(username="alice", password=TEST_PASSWORD))


async def test_create_stores_hash_and_returns_public_fields(
    service: UserService, session: AsyncSession, alice: UserResponse,
):
    assert alice.username == "alice"
    assert alice.is_active is True
    assert alice.last_login_at is None
    assert {"password", "password_hash"}.isdisjoint(alice.model_dump())

    async with session.begin():
        saved = await service.repository.get_by_username("alice")
        assert saved is not None
        assert saved.id == alice.id
        stored_hash = saved.password_hash

    assert stored_hash.startswith("$argon2id$")
    assert await service.password_service.verify_password(TEST_PASSWORD, stored_hash)


async def test_duplicate_username_preserves_original(service: UserService, alice: UserResponse):
    duplicate = UserCreate(username="alice", password="Another test password!")
    with pytest.raises(UsernameTakenError):
        await service.create_user(duplicate)

    assert await service.get_user_by_username("alice") == alice


async def test_get_user_by_id(service: UserService, alice: UserResponse):
    assert await service.get_user_by_id(alice.id) == alice


async def test_unknown_id(service: UserService):
    with pytest.raises(UserNotFoundError):
        await service.get_user_by_id(uuid4())


async def test_missing_username_does_not_leave_transaction_open(
    service: UserService, session: AsyncSession,
):
    with pytest.raises(UserNotFoundError):
        await service.get_user_by_username("missing")

    assert not session.in_transaction()


async def test_rename_after_lookup_in_same_session(service: UserService, alice: UserResponse):
    found = await service.get_user_by_username("alice")
    updated = await service.update_user(data=UserUpdate(username="alice_new"), user_id=found.id)

    assert updated.id == alice.id
    assert updated.username == "alice_new"
    assert await service.get_user_by_username("alice_new") == updated
    with pytest.raises(UserNotFoundError):
        await service.get_user_by_username("alice")


async def test_rename_to_taken_username_rolls_back(service: UserService, alice: UserResponse):
    bob = await service.create_user(UserCreate(username="bob", password=TEST_PASSWORD))
    with pytest.raises(UsernameTakenError):
        await service.update_user(data=UserUpdate(username="bob"), user_id=alice.id)

    assert await service.get_user_by_username("alice") == alice
    assert await service.get_user_by_username("bob") == bob


async def test_update_missing_user(service: UserService):
    with pytest.raises(UserNotFoundError):
        await service.update_user(data=UserUpdate(username="alice"), user_id=uuid4())
