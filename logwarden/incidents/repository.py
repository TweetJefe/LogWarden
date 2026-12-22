from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from logwarden.detection.models import Detection
from logwarden.incidents.enums import IncidentSource, IncidentStatus
from logwarden.incidents.models import Incident, IncidentStatusChange


class IncidentRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def create(self, incident: Incident) -> Incident:
        self.session.add(incident)
        await self.session.flush()
        return incident

    async def delete(self, incident: Incident) -> None:
        await self.session.delete(incident)
        await self.session.flush()

    async def get_incident_by_id(self, incident_id: UUID, *, lock: bool = False) -> Incident | None:
        return await self.session.get(Incident, incident_id, with_for_update=lock, populate_existing=True)

    async def get_incidents(
        self, offset: int, limit: int, status: IncidentStatus | None = None,
        service_id: UUID | None = None, group_id: UUID | None = None, source: IncidentSource | None = None,
    ) -> list[Incident]:
        statement = select(Incident)
        if status is not None:
            statement = statement.where(Incident.status == status)
        if service_id is not None:
            statement = statement.where(Incident.service_id == service_id)
        if group_id is not None:
            statement = statement.where(Incident.group_id == group_id)
        if source == IncidentSource.MANUAL:
            statement = statement.where(Incident.group_id.is_(None))
        elif source == IncidentSource.AUTOMATIC:
            statement = statement.where(Incident.group_id.is_not(None))
        statement = statement.order_by(Incident.created_at.desc(), Incident.id.desc()).limit(limit).offset(offset)
        return list(await self.session.scalars(statement))

    async def status_history(self, incident_id: UUID, limit: int, offset: int) -> list[IncidentStatusChange]:
        statement = (
            select(IncidentStatusChange)
            .where(IncidentStatusChange.incident_id == incident_id)
            .order_by(IncidentStatusChange.id.desc())
            .limit(limit).offset(offset)
        )
        return list(await self.session.scalars(statement))

    async def group_totals(
        self, service_id: UUID, group_ids: list[UUID],
    ) -> list[tuple[UUID, datetime, datetime, int]]:
        await self.session.flush()
        statement = (
            select(Detection.group_id, func.min(Detection.triggered_at), func.max(Detection.triggered_at), func.count())
            .where(Detection.service_id == service_id, Detection.group_id.in_(group_ids))
            .group_by(Detection.group_id)
        )
        return [(group, first, last, count) for group, first, last, count in await self.session.execute(statement)]

    async def lock_groups(self, service_id: UUID, group_ids: list[UUID]) -> dict[UUID, Incident]:
        statement = (
            select(Incident)
            .where(Incident.service_id == service_id, Incident.group_id.in_(group_ids))
            .with_for_update().execution_options(populate_existing=True)
        )
        return {incident.group_id: incident for incident in await self.session.scalars(statement)}

    async def update(
            self,
            incident: Incident,
            changes: dict[str, Any]
    ) -> Incident:
        for field_name, value in changes.items():
            setattr(incident, field_name, value)

        await self.session.flush()
        await self.session.refresh(incident)
        return incident
