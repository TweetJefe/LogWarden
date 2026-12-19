from typing import Annotated

from fastapi import Depends

from logwarden.audit.dependencies import get_audit_service
from logwarden.auth.dependencies import PasswordServiceDependency
from logwarden.auth.repository import AuthRepository
from logwarden.db.dependencies import SessionDependency
from logwarden.users.repository import UserRepository
from logwarden.users.service import UserService


def get_user_repository(
    session: SessionDependency,
) -> UserRepository:
    return UserRepository(session=session)


UserRepositoryDependency = Annotated[
    UserRepository,
    Depends(get_user_repository),
]


def get_user_service(
    repository: UserRepositoryDependency,
    password_service: PasswordServiceDependency,
) -> UserService:
    return UserService(
        repository=repository,
        auth_repository=AuthRepository(repository.session),
        audit_service=get_audit_service(repository.session),
        password_service=password_service,
    )


UserServiceDependency = Annotated[
    UserService,
    Depends(get_user_service),
]
