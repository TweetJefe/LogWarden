from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from logwarden.auth.exceptions import InvalidTokenError
from logwarden.auth.login_dependencies import AuthServiceDependency
from logwarden.users.schemas import UserResponse

bearer = HTTPBearer(scheme_name="BearerAuth", bearerFormat="JWT", auto_error=False)


def get_access_token(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> str:
    if credentials is None:
        raise InvalidTokenError()
    return credentials.credentials


AccessTokenDependency = Annotated[str, Depends(get_access_token)]


async def get_current_user(
    token: AccessTokenDependency,
    service: AuthServiceDependency,
) -> UserResponse:
    return await service.get_current_user(token)


CurrentUserDependency = Annotated[UserResponse, Depends(get_current_user)]
