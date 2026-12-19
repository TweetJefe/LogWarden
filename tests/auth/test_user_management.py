import asyncio
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from logwarden.auth.dependencies import get_password_service
from logwarden.db.dependencies import get_session
from logwarden.main import app
from logwarden.users.dependencies import get_user_repository, get_user_service
from logwarden.users.enums import UserRole
from logwarden.users.models import User
from logwarden.users.repository import UserRepository
from logwarden.users.schemas import UserCreate

pytestmark = pytest.mark.anyio
USERS = "/api/v1/users"
MEMBER = {"username": "new_member", "password": "MemberPassword123!"}
PUBLIC_FIELDS = {"id", "username", "role", "is_active", "created_at", "updated_at", "last_login_at"}


@pytest.fixture
async def admin_headers(pair, user, session: AsyncSession) -> dict[str, str]:
    async with session.begin():
        await session.execute(update(User).where(User.id == user.id).values(role=UserRole.ADMIN))
    return {"Authorization": f"Bearer {pair['access_token']}"}


async def test_create_read_rename_and_login(client: AsyncClient, admin_headers):
    response = await client.post(USERS, headers=admin_headers, json=MEMBER)
    assert response.status_code == 201
    member = response.json()
    assert set(member) == PUBLIC_FIELDS
    assert member["username"] == MEMBER["username"]
    assert member["role"] == "viewer"
    assert member["is_active"] is True
    assert member["last_login_at"] is None

    url = f"{USERS}/{member['id']}"
    assert (await client.get(url, headers=admin_headers)).json() == member
    response = await client.patch(url, headers=admin_headers, json={"username": "renamed"})
    assert response.status_code == 200
    updated = response.json()
    assert updated == {**member, "username": "renamed", "updated_at": updated["updated_at"]}
    assert (await client.get(url, headers=admin_headers)).json() == updated
    login = await client.post("/api/v1/auth/login", json={**MEMBER, "username": "renamed"})
    assert login.status_code == 200


async def test_username_conflicts_leave_user_unchanged(client: AsyncClient, admin_headers, user):
    created = await client.post(USERS, headers=admin_headers, json=MEMBER)
    member = created.json()
    url = f"{USERS}/{member['id']}"
    duplicate = await client.post(USERS, headers=admin_headers, json=MEMBER)
    rename = await client.patch(url, headers=admin_headers, json={"username": user.username})
    for response in (duplicate, rename):
        assert response.status_code == 409
        assert response.json() == {"detail": "Username is already in use"}
    assert (await client.get(url, headers=admin_headers)).json() == member


async def test_user_not_found(client: AsyncClient, admin_headers):
    url = f"{USERS}/{uuid4()}"
    read = await client.get(url, headers=admin_headers)
    rename = await client.patch(url, headers=admin_headers, json={"username": "missing"})
    for response in (read, rename):
        assert response.status_code == 404
        assert response.json() == {"detail": "User not found"}


async def test_invalid_user_requests_do_not_echo_passwords(client: AsyncClient, admin_headers, user):
    for body in (
        {"password": MEMBER["password"]},
        {**MEMBER, "password": "too_short"},
        {**MEMBER, "role": "admin"},
        {**MEMBER, "is_active": False},
    ):
        response = await client.post(USERS, json=body, headers=admin_headers)
        assert response.status_code == 422
        assert body["password"] not in response.text

    url = f"{USERS}/{user.id}"
    for field in ({"role": "viewer"}, {"is_active": False}, {"password": MEMBER["password"]}):
        body = {"username": "renamed", **field}
        response = await client.patch(url, json=body, headers=admin_headers)
        assert response.status_code == 422
        assert MEMBER["password"] not in response.text

    users = (await client.get(USERS, headers=admin_headers)).json()
    assert [row["username"] for row in users] == [user.username]


async def test_list_filters_and_stable_pages(client: AsyncClient, admin_headers, session: AsyncSession):
    async with session.begin():
        for index, (name, role, active) in enumerate([
            ("team_one", UserRole.ENGINEER, False),
            ("team_two", UserRole.ENGINEER, True),
            ("team_three", UserRole.VIEWER, False),
            ("teamxother", UserRole.ENGINEER, False),
        ], start=1):
            session.add(User(
                id=UUID(int=index), username=name, password_hash="unused", role=role, is_active=active,
            ))

    async def names(**params):
        response = await client.get(USERS, headers=admin_headers, params=params)
        assert response.status_code == 200
        assert all(set(row) == PUBLIC_FIELDS for row in response.json())
        return [row["username"] for row in response.json()]

    assert await names(search="EAM_") == ["team_three", "team_two", "team_one"]
    assert await names(search="team_", role="engineer", is_active=False) == ["team_one"]
    assert await names(role="engineer", is_active=True) == ["team_two"]
    assert await names(search="team", limit=2) == ["teamxother", "team_three"]
    assert await names(search="team", limit=2, offset=2) == ["team_two", "team_one"]
    assert await names(search="team", offset=4) == []


async def test_invalid_list_parameters(client: AsyncClient, admin_headers):
    for params in (
        {"limit": 0}, {"limit": 101}, {"offset": -1}, {"offset": 2**63},
        {"search": "x" * 65}, {"role": "unknown"}, {"is_active": "unknown"},
    ):
        response = await client.get(USERS, headers=admin_headers, params=params)
        assert response.status_code == 422, params


async def test_role_changes_apply_to_an_existing_login(client: AsyncClient, admin_headers):
    member = (await client.post(USERS, headers=admin_headers, json=MEMBER)).json()
    url = f"{USERS}/{member['id']}/role"
    login = await client.post("/api/v1/auth/login", json=MEMBER)
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    for role, expected_access in [("admin", 200), ("engineer", 403), ("viewer", 403)]:
        response = await client.patch(url, headers=admin_headers, json={"role": role})
        assert response.status_code == 200
        updated = response.json()
        assert set(updated) == PUBLIC_FIELDS
        assert updated["role"] == role
        assert updated["username"] == member["username"]
        assert updated["id"] == member["id"]
        assert updated["is_active"] is True
        assert (await client.get("/api/v1/auth/me", headers=headers)).json() == updated
        assert (await client.get(USERS, headers=headers)).status_code == expected_access


async def test_last_active_admin_cannot_be_demoted(
    client: AsyncClient, user, admin_headers, session: AsyncSession,
):
    async with session.begin():
        session.add(User(
            username="disabled", role=UserRole.ADMIN, is_active=False, password_hash="unused",
        ))

    url = f"{USERS}/{user.id}/role"
    before = (await client.get(f"{USERS}/{user.id}", headers=admin_headers)).json()
    for role in ("viewer", "engineer"):
        response = await client.patch(url, headers=admin_headers, json={"role": role})
        assert response.status_code == 409
        assert response.json() == {"detail": "At least one active administrator is required"}

    unchanged = await client.patch(url, headers=admin_headers, json={"role": "admin"})
    assert unchanged.status_code == 200
    assert unchanged.json() == before


async def test_change_role_rejects_missing_user_and_invalid_data(client: AsyncClient, user, admin_headers):
    missing = await client.patch(
        f"{USERS}/{uuid4()}/role", headers=admin_headers, json={"role": "viewer"},
    )
    assert missing.status_code == 404
    assert missing.json() == {"detail": "User not found"}

    url = f"{USERS}/{user.id}/role"
    for body in (
        {}, {"role": None}, {"role": "owner"}, {"role": "admin", "username": "other"},
        {"role": "admin", "is_active": False}, {"role": "admin", "password": MEMBER["password"]},
    ):
        response = await client.patch(url, headers=admin_headers, json=body)
        assert response.status_code == 422
        assert response.json() == {"detail": "Invalid user request"}


@pytest.mark.parametrize("demote_self, denied_status", [(True, 409), (False, 403)])
async def test_concurrent_admin_demotions(
    client: AsyncClient, auth_sessions, monkeypatch, credentials, demote_self, denied_status,
):
    async def independent_session():
        async with auth_sessions() as session:
            yield session

    monkeypatch.setitem(app.dependency_overrides, get_session, independent_session)
    admins = []
    async with auth_sessions() as session:
        service = get_user_service(get_user_repository(session), get_password_service())
        for data in (credentials, MEMBER):
            admin = await service.create_user(UserCreate(**data), role=UserRole.ADMIN)
            login = await client.post("/api/v1/auth/login", json=data)
            headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
            admins.append((admin.id, headers))

    barrier = asyncio.Barrier(2)
    lock_admins = UserRepository.lock_admins_and_target

    async def simultaneous_lock(repository, user_id):
        await barrier.wait()
        return await lock_admins(repository, user_id)

    monkeypatch.setattr(UserRepository, "lock_admins_and_target", simultaneous_lock)

    async def demote(index):
        target_id = admins[index if demote_self else 1 - index][0]
        return await client.patch(
            f"{USERS}/{target_id}/role", headers=admins[index][1], json={"role": "viewer"},
        )

    async with asyncio.timeout(10):
        results = await asyncio.gather(demote(0), demote(1))

    assert sorted(response.status_code for response in results) == [200, denied_status]
    async with auth_sessions() as session:
        roles = await session.scalars(select(User.role).where(User.is_active.is_(True)))
        assert sorted(roles) == [UserRole.ADMIN, UserRole.VIEWER]
