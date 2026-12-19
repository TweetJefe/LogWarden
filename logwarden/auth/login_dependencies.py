from typing import Annotated

from fastapi import Depends

from logwarden.auth.dependencies import (
    PasswordServiceDependency,
    TokenServiceDependency,
)
from logwarden.auth.repository import AuthRepository
from logwarden.auth.service import AuthService
from logwarden.users.dependencies import UserRepositoryDependency


def get_auth_service(
    user_repository: UserRepositoryDependency,
    password_service: PasswordServiceDependency,
    token_service: TokenServiceDependency,
) -> AuthService:
    return AuthService(
        user_repository=user_repository,
        auth_repository=AuthRepository(user_repository.session),
        password_service=password_service,
        token_service=token_service,
    )


AuthServiceDependency = Annotated[
    AuthService,
    Depends(get_auth_service),
]
