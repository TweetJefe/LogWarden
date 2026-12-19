from typing import Annotated

from fastapi import Depends

from logwarden.audit.dependencies import get_audit_service
from logwarden.auth.dependencies import (
    PasswordServiceDependency,
    TokenServiceDependency,
)
from logwarden.auth.limits import LoginLimiter
from logwarden.auth.repository import AuthRepository
from logwarden.auth.service import AuthService
from logwarden.db.database import settings
from logwarden.users.dependencies import UserRepositoryDependency


def get_auth_service(
    user_repository: UserRepositoryDependency,
    password_service: PasswordServiceDependency,
    token_service: TokenServiceDependency,
) -> AuthService:
    return AuthService(
        user_repository=user_repository,
        auth_repository=AuthRepository(user_repository.session),
        audit_service=get_audit_service(user_repository.session),
        login_limiter=LoginLimiter(
            user_repository.session,
            key=token_service.secret_key.get_secret_value().encode(),
            ip_limit=settings.login_ip_limit,
            account_limit=settings.login_account_limit,
            window_seconds=settings.login_window_seconds,
        ),
        password_service=password_service,
        token_service=token_service,
    )


AuthServiceDependency = Annotated[
    AuthService,
    Depends(get_auth_service),
]
