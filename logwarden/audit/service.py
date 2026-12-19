from uuid import UUID

from logwarden.audit.enums import AuditAction
from logwarden.audit.models import AuditEvent
from logwarden.audit.repository import AuditRepository
from logwarden.audit.schemas import AuditDetails, AuditEventResponse, AuditFilters


class AuditService:
    def __init__(self, repository: AuditRepository):
        self.repository = repository

    def record(
        self,
        action: AuditAction,
        *,
        actor_id: UUID | None,
        target_user_id: UUID,
        details: AuditDetails,
    ) -> None:
        self.repository.add(AuditEvent(
            action=action.value,
            actor_id=actor_id,
            target_user_id=target_user_id,
            details=details.model_dump(mode="json", exclude_none=True),
        ))

    async def list_events(self, filters: AuditFilters) -> list[AuditEventResponse]:
        async with self.repository.session.begin():
            events = await self.repository.list_events(filters)
            return [AuditEventResponse.model_validate(event) for event in events]
