from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from logwarden.investigations.investigation_status import InvestigationSource
from logwarden.investigations.models import Investigation


class InvestigationRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def create(self, investigation: Investigation) -> Investigation:
        self.session.add(investigation)
        await self.session.flush()
        return investigation

    async def get_by_id(self, investigation_id: UUID) -> Investigation | None:
        return await self.session.get(Investigation, investigation_id, populate_existing=True)

    async def get_for_update(self, investigation_id: UUID) -> Investigation | None:
        return await self.session.get(
            Investigation, investigation_id, with_for_update=True, populate_existing=True,
        )

    async def get_investigations(
        self, limit: int, offset: int, incident_id: UUID | None = None,
        source: InvestigationSource | None = None,
    ) -> list[Investigation]:
        statement = select(Investigation).options(defer(Investigation.result))
        if incident_id is not None:
            statement = statement.where(Investigation.incident_id == incident_id)
        if source == InvestigationSource.AUTOMATIC:
            statement = statement.where(Investigation.triggered_at.is_not(None))
        elif source == InvestigationSource.MANUAL:
            statement = statement.where(Investigation.triggered_at.is_(None))
        statement = (
            statement.order_by(Investigation.created_at.desc(), Investigation.id.desc())
            .limit(limit)
            .offset(offset)
        )
        result = await self.session.execute(statement)
        return list(result.scalars().all())

    async def update(
        self, investigation: Investigation, changes: dict[str, Any],
    ) -> Investigation:
        for field_name, value in changes.items():
            setattr(investigation, field_name, value)
        await self.session.flush()
        await self.session.refresh(investigation)
        return investigation

    async def delete(self, investigation: Investigation) -> None:
        await self.session.delete(investigation)
        await self.session.flush()
