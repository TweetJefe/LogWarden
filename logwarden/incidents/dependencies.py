from typing import Annotated
from fastapi import Depends

from logwarden.db.dependencies import SessionDependency
from logwarden.incidents.repository import IncidentRepository
from logwarden.incidents.service import IncidentService
from logwarden.services.dependencies import ServiceRepositoryDependency


def get_incident_repository(
        session: SessionDependency
) -> IncidentRepository:
    return IncidentRepository(session=session)


IncidentRepositoryDependency = Annotated[
    IncidentRepository,
    Depends(get_incident_repository),
]


def get_incident_service(
    repository: IncidentRepositoryDependency,
    services: ServiceRepositoryDependency,
) -> IncidentService:
    return IncidentService(repository=repository, services=services)


IncidentServiceDependency = Annotated[
    IncidentService,
    Depends(get_incident_service),
]
