from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from logwarden.incidents.models import Incident
from logwarden.investigations.models import Investigation
from logwarden.model_profiles.repository import ProfileRepository
from logwarden.model_profiles.schemas import ProfileSnapshot
from logwarden.monitoring.reader import Position
from logwarden.providers.privacy import ExternalProviderBlocked, ProviderPrivacy
from logwarden.services.models import Service


async def queue_automatic_investigations(
    session: AsyncSession, service: Service, incidents: list[Incident], position: Position,
    privacy: ProviderPrivacy = ProviderPrivacy(),
) -> None:
    if not service.auto_investigation or not incidents:
        return

    model = None if privacy.local_only else service.auto_openrouter_model
    settings: dict = {"model_provider": "openrouter" if model else "local", "model_name": model or "log-errors"}
    if service.auto_model_profile_id is not None:
        profile = await ProfileRepository(session).get(service.auto_model_profile_id)
        if profile is None:
            raise RuntimeError("Missing service model profile")
        snapshot = ProfileSnapshot.model_validate(profile)
        try:
            privacy.check_model(snapshot.provider_type, snapshot.model_name)
            privacy.endpoint(snapshot.provider_type, snapshot.base_url)
        except ExternalProviderBlocked:
            settings = {"model_provider": "local", "model_name": "log-errors"}
        else:
            settings = snapshot.investigation_settings()
    queued_at = datetime.now(UTC)
    session.add_all(
        Investigation(
            incident_id=incident.id, local_only=privacy.local_only,
            **settings,
            queued_at=queued_at,
            triggered_at=incident.last_seen_at,
            trigger_log_path=service.log_path,
            trigger_offset=position.offset,
            trigger_anchor=position.anchor,
        )
        for incident in incidents
    )
