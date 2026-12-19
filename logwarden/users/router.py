from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response, status

from logwarden.auth.authorization import AUTHORIZATION_RESPONSES, require_permission
from logwarden.auth.current_user import AccessTokenDependency
from logwarden.auth.login_dependencies import AuthServiceDependency
from logwarden.auth.permissions import Permission
from logwarden.auth.router import AUTH_HEADERS
from logwarden.auth.schemas import PasswordChange, SessionResponse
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
    responses={
        409: {"description": "Username is already in use"},
        422: {"description": "Invalid user request"},
    },
)
async def create_user(
    data: UserCreate,
    service: UserServiceDependency,
    actor: Annotated[UserResponse, Depends(require_permission(Permission.USER_CREATE))],
) -> UserResponse:
    return await service.create_user(data, actor_id=actor.id)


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
    responses={
        404: {"description": "User not found"},
        409: {"description": "Username is already in use"},
        422: {"description": "Invalid user request"},
    },
)
async def update_user(
    user_id: UUID,
    data: UserUpdate,
    service: UserServiceDependency,
    actor: Annotated[UserResponse, Depends(require_permission(Permission.USER_UPDATE))],
) -> UserResponse:
    return await service.update_user(data=data, user_id=user_id, actor_id=actor.id)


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


@router.patch(
    "/{user_id}/password",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_permission(Permission.USER_RESET_PASSWORD))],
    description=(
        "Reset another user's password. Confirm with your own administrator password. "
        "All sessions of the target user end on success."
    ),
    responses={
        401: {"description": "Invalid session or administrator password"},
        403: {"description": "Insufficient permissions or self-reset"},
        404: {"description": "User not found"},
        422: {"description": "Invalid password change request"},
        429: {"description": "Too many attempts"},
    },
)
async def reset_user_password(
    user_id: UUID,
    data: PasswordChange,
    request: Request,
    token: AccessTokenDependency,
    service: AuthServiceDependency,
) -> Response:
    await service.change_password(
        token,
        data,
        client_host=request.client.host if request.client else "unknown",
        reset_user_id=user_id,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers=AUTH_HEADERS)


@router.get(
    "/{user_id}/sessions",
    response_model=list[SessionResponse],
    dependencies=[Depends(require_permission(Permission.USER_SESSION_READ))],
    responses={404: {"description": "User not found"}},
)
async def list_user_sessions(
    user_id: UUID,
    token: AccessTokenDependency,
    service: AuthServiceDependency,
    response: Response,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=2**63 - 1),
) -> list[SessionResponse]:
    response.headers.update(AUTH_HEADERS)
    return await service.list_sessions(token, user_id=user_id, limit=limit, offset=offset)


@router.delete(
    "/{user_id}/sessions/{session_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_permission(Permission.USER_SESSION_REVOKE))],
    responses={404: {"description": "User or active session not found"}},
)
async def revoke_user_session(
    user_id: UUID, session_id: UUID, token: AccessTokenDependency, service: AuthServiceDependency,
) -> Response:
    await service.revoke_sessions(token, user_id=user_id, session_id=session_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers=AUTH_HEADERS)


@router.delete(
    "/{user_id}/sessions",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_permission(Permission.USER_SESSION_REVOKE))],
    description="End all active sessions of the selected user, including any current session.",
    responses={404: {"description": "User not found"}},
)
async def revoke_all_user_sessions(
    user_id: UUID, token: AccessTokenDependency, service: AuthServiceDependency,
) -> Response:
    await service.revoke_sessions(token, user_id=user_id, session_id=None)
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers=AUTH_HEADERS)
