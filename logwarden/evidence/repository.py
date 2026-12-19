from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from logwarden.evidence.models import Evidence
from logwarden.incidents.models import Incident
from logwarden.investigations.models import Investigation
from logwarden.services.models import Service


class EvidenceRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_incident_and_lock_investigation(
        self, investigation_id: UUID,
    ) -> tuple[Incident, Investigation] | None:
        statement = (
            select(Incident, Investigation)
            .options(defer(Investigation.result))
            .join(Investigation, Investigation.incident_id == Incident.id)
            .where(Investigation.id == investigation_id)
            .with_for_update(of=Investigation)
        )
        row = (await self.session.execute(statement)).one_or_none()
        return (row[0], row[1]) if row is not None else None

    async def log_paths(self, incident: Incident) -> list[str]:
        statement = select(Service.log_path).where(Service.name == incident.service_name)
        if incident.service_id is not None:
            statement = statement.where(Service.id == incident.service_id)
        return list(await self.session.scalars(statement.limit(2)))

    async def get(self, investigation_id: UUID) -> Evidence | None:
        return await self.session.get(Evidence, investigation_id)

    async def save(self, snapshot: Evidence) -> Evidence:
        self.session.add(snapshot)
        await self.session.flush()
        return snapshot
