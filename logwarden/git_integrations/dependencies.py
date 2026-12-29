from typing import Annotated

from fastapi import Depends, Response

from logwarden.auth.authorization import require_permission
from logwarden.auth.permissions import Permission
from logwarden.auth.router import AUTH_HEADERS
from logwarden.db.database import settings
from logwarden.db.dependencies import SessionDependency
from logwarden.git_integrations.repository import GitConnectionRepository
from logwarden.git_integrations.service import GitConnectionService
from logwarden.users.schemas import UserResponse

GitAdmin = Annotated[UserResponse, Depends(require_permission(Permission.GIT_CONNECTION_MANAGE))]


def get_git_connection_repository(session: SessionDependency) -> GitConnectionRepository:
    return GitConnectionRepository(session)


GitConnectionRepositoryDependency = Annotated[GitConnectionRepository, Depends(get_git_connection_repository)]


def get_git_connection_service(
    admin: GitAdmin, repository: GitConnectionRepositoryDependency, response: Response,
) -> GitConnectionService:
    response.headers.update(AUTH_HEADERS)
    return GitConnectionService(repository, settings, admin)


GitConnectionServiceDependency = Annotated[GitConnectionService, Depends(get_git_connection_service)]
