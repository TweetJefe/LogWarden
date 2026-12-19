from fastapi import APIRouter, Response, status

from logwarden.auth.current_user import CurrentUserDependency
from logwarden.auth.login_dependencies import AuthServiceDependency
from logwarden.auth.schemas import LoginRequest, TokenResponse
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
    },
)
async def login(
    data: LoginRequest,
    service: AuthServiceDependency,
    response: Response,
) -> TokenResponse:
    response.headers.update(AUTH_HEADERS)

    return await service.login(data)


@router.get(
    "/me",
    response_model=UserResponse,
    responses={401: {"description": "Missing or invalid access token"}},
)
async def me(current_user: CurrentUserDependency, response: Response) -> UserResponse:
    response.headers.update(AUTH_HEADERS)
    return current_user
