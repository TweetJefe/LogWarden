from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from logwarden.evidence.models import Evidence
from logwarden.incidents.models import Incident
from logwarden.investigations.models import Investigation


class EvidenceRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_incident_and_lock_investigation(self, investigation_id: UUID) -> Incident | None:
        statement = (
            select(Incident)
            .join(Investigation, Investigation.incident_id == Incident.id)
            .where(Investigation.id == investigation_id)
            .with_for_update(of=Investigation)
        )
        return await self.session.scalar(statement)

    async def get(self, investigation_id: UUID) -> Evidence | None:
        return await self.session.get(Evidence, investigation_id)

    async def save(self, snapshot: Evidence) -> Evidence:
        self.session.add(snapshot)
        await self.session.flush()
        return snapshot
