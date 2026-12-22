from uuid import UUID

from fastapi import APIRouter, Query, Request, Response, status

from logwarden.auth.current_user import AccessTokenDependency, CurrentUserDependency
from logwarden.auth.login_dependencies import AuthServiceDependency
from logwarden.auth.schemas import (
    LoginRequest,
    PasswordChange,
    RefreshRequest,
    SessionResponse,
    TokenResponse,
)
from logwarden.users.schemas import UserResponse


AUTH_HEADERS = {"Cache-Control": "no-store", "Pragma": "no-cache"}

router = APIRouter(
    prefix="/auth",
    tags=["Authentication"],
)


@router.post(
    "/login",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
    responses={
        401: {"description": "Invalid username or password"},
        422: {"description": "Invalid login request"},
        429: {
            "description": "Too many login attempts",
            "headers": {"Retry-After": {"schema": {"type": "integer", "minimum": 1}}},
        },
    },
)
async def login(
    data: LoginRequest,
    request: Request,
    service: AuthServiceDependency,
    response: Response,
) -> TokenResponse:
    response.headers.update(AUTH_HEADERS)

    return await service.login(data, client_host=request.client.host if request.client else "unknown")


@router.post(
    "/refresh",
    response_model=TokenResponse,
    responses={
        401: {"description": "Invalid or expired refresh token"},
        422: {"description": "Invalid refresh request"},
    },
)
async def refresh(
    data: RefreshRequest,
    service: AuthServiceDependency,
    response: Response,
) -> TokenResponse:
    response.headers.update(AUTH_HEADERS)
    return await service.refresh(data)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={401: {"description": "Missing or invalid access token"}},
)
async def logout(token: AccessTokenDependency, service: AuthServiceDependency) -> Response:
    await service.logout(token)
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers=AUTH_HEADERS)


@router.get(
    "/me",
    response_model=UserResponse,
    responses={401: {"description": "Missing or invalid access token"}},
)
async def me(current_user: CurrentUserDependency, response: Response) -> UserResponse:
    response.headers.update(AUTH_HEADERS)
    return current_user


@router.patch(
    "/me/password",
    status_code=status.HTTP_204_NO_CONTENT,
    description="Confirm your current password. All your sessions end on success.",
    responses={
        401: {"description": "Invalid session or current password"},
        422: {"description": "Invalid password change request"},
        429: {"description": "Too many attempts"},
    },
)
async def change_password(
    data: PasswordChange,
    request: Request,
    token: AccessTokenDependency,
    service: AuthServiceDependency,
) -> Response:
    await service.change_password(
        token, data, client_host=request.client.host if request.client else "unknown",
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers=AUTH_HEADERS)


@router.get(
    "/me/sessions",
    response_model=list[SessionResponse],
    responses={401: {"description": "Missing or invalid access token"}},
)
async def list_my_sessions(
    token: AccessTokenDependency,
    service: AuthServiceDependency,
    response: Response,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=2**63 - 1),
) -> list[SessionResponse]:
    response.headers.update(AUTH_HEADERS)
    return await service.list_sessions(token, user_id=None, limit=limit, offset=offset)


@router.delete(
    "/me/sessions/{session_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        401: {"description": "Missing or invalid access token"},
        404: {"description": "Active session not found"},
    },
)
async def revoke_my_session(
    session_id: UUID, token: AccessTokenDependency, service: AuthServiceDependency,
) -> Response:
    await service.revoke_sessions(token, user_id=None, session_id=session_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers=AUTH_HEADERS)


@router.delete(
    "/me/sessions",
    status_code=status.HTTP_204_NO_CONTENT,
    description="End all your active sessions, including the current one.",
    responses={401: {"description": "Missing or invalid access token"}},
)
async def revoke_all_my_sessions(token: AccessTokenDependency, service: AuthServiceDependency) -> Response:
    await service.revoke_sessions(token, user_id=None, session_id=None)
    return Response(status_code=status.HTTP_204_NO_CONTENT, headers=AUTH_HEADERS)
