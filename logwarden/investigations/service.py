from datetime import datetime, timezone
from uuid import UUID

from logwarden.incidents.exceptions import IncidentNotFoundError
from logwarden.incidents.repository import IncidentRepository
from logwarden.investigations.exceptions import (
    InvestigationConflictError,
    InvestigationNotFoundError,
    ReportNotFoundError,
)
from logwarden.investigations.investigation_status import InvestigationSource, InvestigationStatus
from logwarden.investigations.models import Investigation
from logwarden.investigations.repository import InvestigationRepository
from logwarden.investigations.schemas import (
    InvestigationCreate,
    InvestigationDetail,
    InvestigationResponse,
    InvestigationUpdate,
)
from logwarden.investigations.usage import UsagePeriod, UsageSummary
from logwarden.reports.models import Report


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

    async def start(self, investigation_id: UUID) -> InvestigationResponse:
        async with self.repository.session.begin():
            entity = await self.repository.get_for_update(investigation_id)
            if entity is None:
                raise InvestigationNotFoundError(investigation_id)
            if entity.status == InvestigationStatus.PENDING and entity.queued_at is None:
                entity.queued_at = datetime.now(timezone.utc)
            return InvestigationResponse.model_validate(entity)

    async def get_by_id(self, investigation_id: UUID) -> InvestigationDetail:
        async with self.repository.session.begin():
            entity = await self.repository.get_by_id(investigation_id)
            if entity is None:
                raise InvestigationNotFoundError(investigation_id)
            return InvestigationDetail.model_validate(entity)

    async def get_report(self, investigation_id: UUID) -> Report:
        detail = await self.get_by_id(investigation_id)
        report = detail.exportable_report
        if report is None:
            raise ReportNotFoundError(investigation_id)
        return report

    async def usage(self, period: UsagePeriod) -> UsageSummary:
        end = datetime.now(timezone.utc)
        start = period.start(end)
        async with self.repository.session.begin():
            totals, models, agents = await self.repository.usage(start, end)
        return UsageSummary(
            period=period, start=start, end=end, totals=totals, by_model=models, by_agent=agents,
        )

    async def get_investigations(
        self, limit: int, offset: int, incident_id: UUID | None = None,
        source: InvestigationSource | None = None,
    ) -> list[InvestigationResponse]:
        async with self.repository.session.begin():
            entities = await self.repository.get_investigations(limit, offset, incident_id, source)
            return [InvestigationResponse.model_validate(entity) for entity in entities]

    async def update(
        self, investigation_id: UUID, data: InvestigationUpdate,
    ) -> InvestigationResponse:
        async with self.repository.session.begin():
            entity = await self.repository.get_for_update(investigation_id)
            if entity is None:
                raise InvestigationNotFoundError(investigation_id)
            if entity.status != InvestigationStatus.PENDING or entity.queued_at is not None:
                raise InvestigationConflictError(investigation_id)
            updated = await self.repository.update(
                entity, data.model_dump(exclude_unset=True),
            )
            response = InvestigationResponse.model_validate(updated)
        return response

    async def delete(self, investigation_id: UUID) -> None:
        async with self.repository.session.begin():
            entity = await self.repository.get_for_update(investigation_id)
            if entity is None:
                raise InvestigationNotFoundError(investigation_id)
            if entity.status != InvestigationStatus.PENDING or entity.queued_at is not None:
                raise InvestigationConflictError(investigation_id)
            await self.repository.delete(entity)
