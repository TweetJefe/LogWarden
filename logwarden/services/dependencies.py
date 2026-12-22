from typing import Annotated

from fastapi import Depends

from logwarden.db.database import settings
from logwarden.db.dependencies import SessionDependency
from logwarden.services.repository import ServiceRepository
from logwarden.services.service import ServiceRegistry


def get_service_repository(session: SessionDependency) -> ServiceRepository:
    return ServiceRepository(session)


ServiceRepositoryDependency = Annotated[ServiceRepository, Depends(get_service_repository)]


def get_service_registry(repository: ServiceRepositoryDependency) -> ServiceRegistry:
    return ServiceRegistry(repository, settings.log_source_root, local_only=settings.llm_local_only)


ServiceRegistryDependency = Annotated[ServiceRegistry, Depends(get_service_registry)]
