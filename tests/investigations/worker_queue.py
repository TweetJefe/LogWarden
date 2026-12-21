from datetime import UTC, datetime, timedelta

from logwarden.incidents.models import Incident
from logwarden.investigations.models import Investigation


async def enqueue(sessions, order, *, automatic=True, provider="openrouter"):
    queued_at = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=order)
    async with sessions.begin() as session:
        incident = Incident(service_name=f"service-{order}", description="failure", error_code=500)
        session.add(incident)
        await session.flush()
        run = Investigation(
            incident_id=incident.id, model_provider=provider, model_name=f"model-{order}",
            queued_at=queued_at,
        )
        if automatic:
            run.triggered_at = queued_at
            run.trigger_log_path = "app.jsonl"
            run.trigger_offset = 100
            run.trigger_anchor = "a" * 64
        session.add(run)
        await session.flush()
        return run.id
