from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from logwarden.incidents.models import Incident
from logwarden.investigations.models import Investigation
from logwarden.monitoring.reader import Position
from logwarden.services.models import Service


async def queue_automatic_investigations(
    session: AsyncSession, service: Service, incidents: list[Incident], position: Position, local_only: bool = False,
) -> None:
    if not service.auto_investigation or not incidents:
        return

    model = None if local_only else service.auto_openrouter_model
    queued_at = datetime.now(UTC)
    session.add_all(
        Investigation(
            incident_id=incident.id, local_only=local_only,
            model_provider="openrouter" if model else "local",
            model_name=model or "log-errors",
            queued_at=queued_at,
            triggered_at=incident.last_seen_at,
            trigger_log_path=service.log_path,
            trigger_offset=position.offset,
            trigger_anchor=position.anchor,
        )
        for incident in incidents
    )
