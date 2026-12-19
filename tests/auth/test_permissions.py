from collections.abc import AsyncIterator
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from logwarden.auth.authorization import require_permission
from logwarden.auth.exceptions import PermissionDeniedError
from logwarden.auth.permissions import Permission, ROLE_PERMISSIONS, check_permission
from logwarden.main import app
from logwarden.users.enums import UserRole
from logwarden.users.models import User
from logwarden.users.schemas import UserResponse

READERS = {UserRole.ADMIN, UserRole.ENGINEER, UserRole.VIEWER}
OPERATORS = {UserRole.ADMIN, UserRole.ENGINEER}
ADMINS = {UserRole.ADMIN}

EXPECTED_ROLES = {
    Permission.INCIDENT_READ: READERS,
    Permission.INCIDENT_CREATE: OPERATORS,
    Permission.INCIDENT_UPDATE: OPERATORS,
    Permission.INCIDENT_DELETE: ADMINS,
    Permission.INVESTIGATION_LIST: READERS,
    Permission.INVESTIGATION_READ: OPERATORS,
    Permission.INVESTIGATION_CREATE: OPERATORS,
    Permission.INVESTIGATION_UPDATE: OPERATORS,
    Permission.INVESTIGATION_START: OPERATORS,
    Permission.INVESTIGATION_DELETE: ADMINS,
    Permission.EVIDENCE_READ: OPERATORS,
    Permission.EVIDENCE_CAPTURE: OPERATORS,
}


def test_policy_covers_all_roles_and_permissions():
    assert set(ROLE_PERMISSIONS) == set(UserRole)
    assert set(EXPECTED_ROLES) == set(Permission)


@pytest.mark.parametrize("role", list(UserRole))
@pytest.mark.parametrize("permission", list(Permission))
def test_role_grants(role: UserRole, permission: Permission):
    if role in EXPECTED_ROLES[permission]:
        check_permission(role, permission)
    else:
        with pytest.raises(PermissionDeniedError):
            check_permission(role, permission)


@pytest.fixture
async def protected_client(client: AsyncClient) -> AsyncIterator[AsyncClient]:
    api = FastAPI(exception_handlers=app.exception_handlers)
    api.dependency_overrides = app.dependency_overrides

    @api.post("/start")
    async def start(
        user: Annotated[UserResponse, Depends(require_permission(Permission.INVESTIGATION_START))],
    ):
        return {"id": user.id, "role": user.role}

    @api.delete("/incident", dependencies=[Depends(require_permission(Permission.INCIDENT_DELETE))])
    async def remove():
        return {"deleted": True}

    async with AsyncClient(transport=ASGITransport(app=api), base_url=client.base_url) as protected:
        yield protected


@pytest.mark.anyio
@pytest.mark.parametrize("value", [None, "Bearer invalid.token"])
async def test_authentication_required_before_authorization(protected_client: AsyncClient, value):
    headers = {"Authorization": value} if value else {}
    response = await protected_client.post("/start", headers=headers)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.anyio
async def test_access_follows_current_database_role(
    pair, user: UserResponse, session: AsyncSession, protected_client: AsyncClient,
):
    headers = {"Authorization": f"Bearer {pair['access_token']}"}
    response = await protected_client.post("/start", headers=headers)
    assert response.status_code == 403
    assert response.json() == {"detail": "Insufficient permissions"}
    assert response.headers["cache-control"] == "no-store"
    assert "www-authenticate" not in response.headers

    async def change_role(role: UserRole):
        async with session.begin():
            await session.execute(update(User).where(User.id == user.id).values(role=role))

    await change_role(UserRole.ENGINEER)
    response = await protected_client.post("/start", headers=headers)
    assert response.status_code == 200
    assert response.json() == {"id": str(user.id), "role": "engineer"}
    assert (await protected_client.delete("/incident", headers=headers)).status_code == 403

    await change_role(UserRole.ADMIN)
    assert (await protected_client.delete("/incident", headers=headers)).status_code == 200

    await change_role(UserRole.VIEWER)
    assert (await protected_client.delete("/incident", headers=headers)).status_code == 403
    assert (await protected_client.post("/start", headers=headers)).status_code == 403
    assert not session.in_transaction()


@pytest.mark.anyio
async def test_revoked_session_cannot_use_admin_permissions(
    pair, user: UserResponse, session: AsyncSession, client: AsyncClient, protected_client: AsyncClient,
):
    async with session.begin():
        await session.execute(update(User).where(User.id == user.id).values(role=UserRole.ADMIN))

    headers = {"Authorization": f"Bearer {pair['access_token']}"}
    assert (await protected_client.delete("/incident", headers=headers)).status_code == 200
    assert (await client.post("/api/v1/auth/logout", headers=headers)).status_code == 204
    assert (await protected_client.delete("/incident", headers=headers)).status_code == 401
