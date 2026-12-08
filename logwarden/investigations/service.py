from uuid import UUID

from logwarden.incidents.exceptions import IncidentNotFoundError
from logwarden.incidents.repository import IncidentRepository
from logwarden.investigations.exceptions import (
    InvestigationConflictError,
    InvestigationNotFoundError,
)
from logwarden.investigations.investigation_status import InvestigationStatus
from logwarden.investigations.models import Investigation
from logwarden.investigations.repository import InvestigationRepository
from logwarden.investigations.schemas import (
    InvestigationCreate,
    InvestigationResponse,
    InvestigationUpdate,
)


class InvestigationService:
    def __init__(
        self, repository: InvestigationRepository,
        incident_repository: IncidentRepository,
    ):
        self.repository = repository
        self.incident_repository = incident_repository

    async def create(self, data: InvestigationCreate) -> InvestigationResponse:
        async with self.repository.session.begin():
            incident = await self.incident_repository.get_incident_by_id(data.incident_id)
            if incident is None:
                raise IncidentNotFoundError(data.incident_id)
            entity = Investigation(**data.model_dump())
            created = await self.repository.create(entity)
            response = InvestigationResponse.model_validate(created)
        return response

    async def get_by_id(self, investigation_id: UUID) -> InvestigationResponse:
        async with self.repository.session.begin():
            entity = await self.repository.get_by_id(investigation_id)
            if entity is None:
                raise InvestigationNotFoundError(investigation_id)
            return InvestigationResponse.model_validate(entity)

    async def get_investigations(
        self, limit: int, offset: int, incident_id: UUID | None = None,
    ) -> list[InvestigationResponse]:
        entities = await self.repository.get_investigations(limit, offset, incident_id)
        return [InvestigationResponse.model_validate(entity) for entity in entities]

    async def update(
        self, investigation_id: UUID, data: InvestigationUpdate,
    ) -> InvestigationResponse:
        async with self.repository.session.begin():
            entity = await self.repository.get_by_id(investigation_id)
            if entity is None:
                raise InvestigationNotFoundError(investigation_id)
            if entity.status != InvestigationStatus.PENDING:
                raise InvestigationConflictError(investigation_id)
            updated = await self.repository.update(
                entity, data.model_dump(exclude_unset=True),
            )
            response = InvestigationResponse.model_validate(updated)
        return response

    async def delete(self, investigation_id: UUID) -> None:
        async with self.repository.session.begin():
            entity = await self.repository.get_by_id(investigation_id)
            if entity is None:
                raise InvestigationNotFoundError(investigation_id)
            if entity.status != InvestigationStatus.PENDING:
                raise InvestigationConflictError(investigation_id)
            await self.repository.delete(entity)
