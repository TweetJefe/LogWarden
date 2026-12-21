from typing import Annotated

from fastapi import Depends

from logwarden.db.dependencies import SessionDependency
from logwarden.incidents.dependencies import IncidentRepositoryDependency
from logwarden.investigations.repository import InvestigationRepository
from logwarden.investigations.service import InvestigationService
from logwarden.model_profiles.dependencies import ProfileRepositoryDependency


def get_investigation_repository(
    session: SessionDependency,
) -> InvestigationRepository:
    return InvestigationRepository(session=session)


InvestigationRepositoryDependency = Annotated[
    InvestigationRepository, Depends(get_investigation_repository),
]


def get_investigation_service(
    repository: InvestigationRepositoryDependency,
    incident_repository: IncidentRepositoryDependency,
    profiles: ProfileRepositoryDependency,
) -> InvestigationService:
    return InvestigationService(
        repository=repository, incident_repository=incident_repository, profiles=profiles,
    )


InvestigationServiceDependency = Annotated[
    InvestigationService, Depends(get_investigation_service),
]
