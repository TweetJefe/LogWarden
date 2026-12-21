from typing import Annotated

from fastapi import Depends, Response

from logwarden.auth.authorization import require_permission
from logwarden.auth.permissions import Permission
from logwarden.auth.router import AUTH_HEADERS
from logwarden.db.database import settings
from logwarden.db.dependencies import SessionDependency
from logwarden.providers.repository import ProviderRepository
from logwarden.providers.service import ProviderService
from logwarden.users.schemas import UserResponse

ProviderAdmin = Annotated[UserResponse, Depends(require_permission(Permission.PROVIDER_MANAGE))]


def get_provider_repository(session: SessionDependency) -> ProviderRepository:
    return ProviderRepository(session)


ProviderRepositoryDependency = Annotated[ProviderRepository, Depends(get_provider_repository)]


def get_provider_service(
    admin: ProviderAdmin, repository: ProviderRepositoryDependency, response: Response,
) -> ProviderService:
    response.headers.update(AUTH_HEADERS)
    return ProviderService(repository, settings.provider_encryption_key, admin.id)


ProviderServiceDependency = Annotated[ProviderService, Depends(get_provider_service)]
