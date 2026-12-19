from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status

from logwarden.auth.authorization import AUTHORIZATION_RESPONSES, require_permission
from logwarden.auth.permissions import Permission
from logwarden.users.dependencies import UserServiceDependency
from logwarden.users.enums import UserRole
from logwarden.users.schemas import (
    UserCreate,
    UserResponse,
    UserRoleUpdate,
    UserStatusUpdate,
    UserUpdate,
)

router = APIRouter(prefix="/users", tags=["users"], responses=AUTHORIZATION_RESPONSES)


@router.post(
    "",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permission(Permission.USER_CREATE))],
    responses={
        409: {"description": "Username is already in use"},
        422: {"description": "Invalid user request"},
    },
)
async def create_user(data: UserCreate, service: UserServiceDependency) -> UserResponse:
    return await service.create_user(data)


@router.get(
    "",
    response_model=list[UserResponse],
    dependencies=[Depends(require_permission(Permission.USER_READ))],
)
async def get_users(
    service: UserServiceDependency,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=2**63 - 1),
    search: str | None = Query(default=None, max_length=64, pattern=r"^[a-zA-Z0-9_]+$"),
    role: UserRole | None = None,
    is_active: bool | None = None,
) -> list[UserResponse]:
    return await service.get_users(
        limit=limit,
        offset=offset,
        search=search,
        role=role,
        is_active=is_active,
    )


@router.get(
    "/{user_id}",
    response_model=UserResponse,
    dependencies=[Depends(require_permission(Permission.USER_READ))],
    responses={404: {"description": "User not found"}},
)
async def get_user(user_id: UUID, service: UserServiceDependency) -> UserResponse:
    return await service.get_user_by_id(user_id)


@router.patch(
    "/{user_id}",
    response_model=UserResponse,
    dependencies=[Depends(require_permission(Permission.USER_UPDATE))],
    responses={
        404: {"description": "User not found"},
        409: {"description": "Username is already in use"},
        422: {"description": "Invalid user request"},
    },
)
async def update_user(
    user_id: UUID, data: UserUpdate, service: UserServiceDependency,
) -> UserResponse:
    return await service.update_user(data=data, user_id=user_id)


@router.patch(
    "/{user_id}/role",
    response_model=UserResponse,
    responses={
        404: {"description": "User not found"},
        409: {"description": "At least one active administrator is required"},
        422: {"description": "Invalid user request"},
    },
)
async def change_user_role(
    user_id: UUID,
    data: UserRoleUpdate,
    service: UserServiceDependency,
    actor: Annotated[UserResponse, Depends(require_permission(Permission.USER_CHANGE_ROLE))],
) -> UserResponse:
    return await service.change_role(actor_id=actor.id, user_id=user_id, role=data.role)


@router.patch(
    "/{user_id}/status",
    response_model=UserResponse,
    description="Disabling a user revokes all active sessions. Re-enabling requires a new login.",
    responses={
        404: {"description": "User not found"},
        409: {"description": "At least one active administrator is required"},
        422: {"description": "Invalid user request"},
    },
)
async def change_user_status(
    user_id: UUID,
    data: UserStatusUpdate,
    service: UserServiceDependency,
    actor: Annotated[UserResponse, Depends(require_permission(Permission.USER_CHANGE_STATUS))],
) -> UserResponse:
    return await service.change_status(actor_id=actor.id, user_id=user_id, is_active=data.is_active)
