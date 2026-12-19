from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from logwarden.auth.login_dependencies import AuthServiceDependency
from logwarden.users.schemas import UserResponse

bearer = HTTPBearer(scheme_name="BearerAuth", bearerFormat="JWT", auto_error=False)


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    service: AuthServiceDependency,
) -> UserResponse:
    token = credentials.credentials if credentials else None
    return await service.get_current_user(token)


CurrentUserDependency = Annotated[UserResponse, Depends(get_current_user)]
