from fastapi import APIRouter, Request, Response, status

from logwarden.auth.current_user import AccessTokenDependency, CurrentUserDependency
from logwarden.auth.login_dependencies import AuthServiceDependency
from logwarden.auth.schemas import LoginRequest, PasswordChange, RefreshRequest, TokenResponse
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
