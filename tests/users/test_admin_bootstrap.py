import asyncio
import os
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from logwarden.audit.enums import AuditAction
from logwarden.audit.models import AuditEvent
from logwarden.auth.dependencies import get_password_service
from logwarden.users.dependencies import get_user_repository, get_user_service
from logwarden.users.enums import AdminBootstrapStatus, UserRole
from logwarden.users.models import User
from logwarden.users.schemas import UserCreate

pytestmark = pytest.mark.anyio
FIRST = UserCreate(username="first_admin", password="First test password!")
SECOND = UserCreate(username="second_admin", password="Second test password!")


def service(session):
    return get_user_service(get_user_repository(session), get_password_service())


async def test_bootstrap_creates_one_audited_admin_and_preserves_password(session):
    users = service(session)
    assert await users.bootstrap_admin() == AdminBootstrapStatus.REQUIRED
    assert await users.bootstrap_admin(FIRST) == AdminBootstrapStatus.CREATED
    assert await users.bootstrap_admin() == AdminBootstrapStatus.EXISTING
    assert await users.bootstrap_admin(SECOND) == AdminBootstrapStatus.EXISTING
    changed = UserCreate(username=FIRST.username, password=SECOND.password)
    assert await users.bootstrap_admin(changed) == AdminBootstrapStatus.EXISTING
    async with session.begin():
        admin = (await session.scalars(select(User))).one()
        event = (await session.scalars(select(AuditEvent))).one()
        assert admin.username == FIRST.username and admin.role == UserRole.ADMIN and admin.is_active
        assert event.action == AuditAction.USER_CREATED and event.actor_id is None and event.target_user_id == admin.id
        assert set(event.details) == {"username", "role", "is_active"}
        assert await users.password_service.verify_password(FIRST.password.get_secret_value(), admin.password_hash)


@pytest.mark.parametrize("role", [UserRole.ADMIN, UserRole.VIEWER])
async def test_existing_users_without_an_active_admin_require_manual_recovery(session, role):
    users = service(session)
    account = await users.create_user(FIRST, role=role)
    if role == UserRole.ADMIN:
        async with session.begin():
            user = await session.get(User, account.id)
            user.is_active = False
    assert await users.bootstrap_admin() == AdminBootstrapStatus.BLOCKED
    assert await users.bootstrap_admin(SECOND) == AdminBootstrapStatus.BLOCKED
    async with session.begin():
        saved = (await session.scalars(select(User))).one()
        assert saved.id == account.id and saved.role == role
        assert saved.is_active == (role != UserRole.ADMIN)


async def test_simultaneous_setup_with_different_usernames_creates_one_admin():
    url = os.getenv("LOGWARDEN_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set LOGWARDEN_TEST_DATABASE_URL to run the PostgreSQL user tests")
    engine = create_async_engine(url)
    schema = f"test_admin_{uuid4().hex}"
    barrier = asyncio.Barrier(2)

    async def create(data):
        async with engine.connect() as conn:
            await conn.execute(text(f"SET search_path TO {schema}"))
            await conn.commit()
            async with AsyncSession(conn) as session:
                await barrier.wait()
                return await service(session).bootstrap_admin(data)

    try:
        async with engine.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
            await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
            await conn.run_sync(User.__table__.create)
            await conn.run_sync(AuditEvent.__table__.create)
        async with asyncio.timeout(30):
            async with asyncio.TaskGroup() as group:
                tasks = [group.create_task(create(data)) for data in (FIRST, SECOND)]
        assert {task.result() for task in tasks} == {AdminBootstrapStatus.CREATED, AdminBootstrapStatus.EXISTING}
        async with engine.begin() as conn:
            await conn.execute(text(f"SET LOCAL search_path TO {schema}"))
            assert await conn.scalar(select(func.count()).select_from(User)) == 1
            assert await conn.scalar(select(func.count()).select_from(AuditEvent)) == 1
    finally:
        try:
            async with engine.begin() as conn:
                await conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        finally:
            await engine.dispose()
