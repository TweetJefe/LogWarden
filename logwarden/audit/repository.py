from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from logwarden.audit.models import AuditEvent
from logwarden.audit.schemas import AuditFilters


class AuditRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    def add(self, event: AuditEvent) -> None:
        self.session.add(event)

    async def list_events(self, filters: AuditFilters) -> list[AuditEvent]:
        statement = select(AuditEvent)
        if filters.actor_id is not None:
            statement = statement.where(AuditEvent.actor_id == filters.actor_id)
        if filters.target_user_id is not None:
            statement = statement.where(AuditEvent.target_user_id == filters.target_user_id)
        if filters.action is not None:
            statement = statement.where(AuditEvent.action == filters.action.value)
        if filters.created_from is not None:
            statement = statement.where(AuditEvent.created_at >= filters.created_from)
        if filters.created_to is not None:
            statement = statement.where(AuditEvent.created_at < filters.created_to)

        statement = (
            statement.order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
            .limit(filters.limit)
            .offset(filters.offset)
        )
        return list(await self.session.scalars(statement))
