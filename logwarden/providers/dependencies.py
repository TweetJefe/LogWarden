from typing import Annotated

from fastapi import Depends, Response

from logwarden.auth.authorization import require_permission
from logwarden.auth.permissions import Permission
from logwarden.auth.router import AUTH_HEADERS
from logwarden.db.database import settings
from logwarden.db.dependencies import SessionDependency
from logwarden.providers.repository import ProviderRepository
from logwarden.providers.secrets import ProviderKeys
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
    keys = ProviderKeys(
        master_key=settings.provider_encryption_key,
        openrouter_api_key=settings.openrouter_api_key,
        compatible_base_url=settings.openai_compatible_base_url,
        compatible_api_key=settings.openai_compatible_api_key,
    )
    return ProviderService(repository, keys, admin.id, settings.provider_privacy)


ProviderServiceDependency = Annotated[ProviderService, Depends(get_provider_service)]
