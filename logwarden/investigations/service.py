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
    AgentProfileIds,
    InvestigationCreate,
    InvestigationDetail,
    InvestigationResponse,
    InvestigationUpdate,
)
from logwarden.investigations.usage import UsagePeriod, UsageProvider, UsageSummary
from logwarden.model_profiles.exceptions import ProfileConflictError
from logwarden.model_profiles.repository import ProfileRepository
from logwarden.model_profiles.schemas import ProfileSnapshot
from logwarden.model_profiles.service import snapshot_profile
from logwarden.providers.configuration import ProviderType
from logwarden.reports.models import Report


class InvestigationService:
    def __init__(
        self, repository: InvestigationRepository,
        incident_repository: IncidentRepository,
        profiles: ProfileRepository,
    ):
        self.repository = repository
        self.incident_repository = incident_repository
        self.profiles = profiles

    async def _profile_settings(self, profile_id: UUID) -> dict:
        profile = await snapshot_profile(self.profiles, profile_id)
        return {
            "model_profile": profile.model_dump(mode="json"),
            "model_provider": profile.provider_type.value,
            "model_name": profile.model_name,
        }

    async def _agent_profiles(self, assignments: AgentProfileIds) -> dict | None:
        profiles = {}
        for profile_id in set(assignments.values()):
            profile = await snapshot_profile(self.profiles, profile_id)
            profiles[profile_id] = profile.model_dump(mode="json")
        return {stage: profiles[profile_id] for stage, profile_id in assignments.items()} or None

    async def _fallback_profiles(self, ids: list[UUID]) -> list[dict] | None:
        return [
            (await snapshot_profile(self.profiles, profile_id)).model_dump(mode="json")
            for profile_id in ids
        ] or None

    @staticmethod
    def _validate_routes(
        provider: str, primary: dict | None, agents: dict | None, fallbacks: list[dict] | None,
    ) -> None:
        if (agents or fallbacks) and provider.casefold().replace("_", "-") not in ProviderType:
            raise ProfileConflictError("Agent profiles require an LLM provider or a default model profile")
        selected = {profile["id"] for profile in (agents or {}).values()}
        if primary:
            selected.add(primary["id"])
        if any(profile["id"] in selected for profile in fallbacks or ()):
            raise ProfileConflictError("A primary profile cannot also be a fallback")

    async def create(self, data: InvestigationCreate) -> InvestigationResponse:
        async with self.repository.session.begin():
            incident = await self.incident_repository.get_incident_by_id(data.incident_id)
            if incident is None:
                raise IncidentNotFoundError(data.incident_id)
            if data.model_profile_id is not None:
                values = await self._profile_settings(data.model_profile_id)
            else:
                values = {"model_provider": data.model_provider, "model_name": data.model_name}
            values["agent_profiles"] = await self._agent_profiles(data.agent_profile_ids)
            values["fallback_profiles"] = await self._fallback_profiles(data.fallback_profile_ids)
            self._validate_routes(
                values["model_provider"], values.get("model_profile"), values["agent_profiles"], values["fallback_profiles"],
            )
            entity = Investigation(incident_id=data.incident_id, **values)
            created = await self.repository.create(entity)
            response = InvestigationResponse.model_validate(created)
        return response

    async def start(self, investigation_id: UUID) -> InvestigationResponse:
        async with self.repository.session.begin():
            entity = await self.repository.get_for_update(investigation_id)
            if entity is None:
                raise InvestigationNotFoundError(investigation_id)
            if entity.status == InvestigationStatus.PENDING and entity.queued_at is None:
                snapshots = list((entity.agent_profiles or {}).values())
                snapshots.extend(entity.fallback_profiles or ())
                if entity.model_profile is not None:
                    snapshots.append(entity.model_profile)
                for profile in {ProfileSnapshot.model_validate(item) for item in snapshots}:
                    if await self.profiles.active_provider(profile) is None:
                        raise ProfileConflictError("Model profile or provider is no longer available")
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

    async def usage(
        self, period: UsagePeriod, provider: UsageProvider | None = None, provider_id: UUID | None = None,
    ) -> UsageSummary:
        provider = provider or ("all" if provider_id else "openrouter")
        end = datetime.now(timezone.utc)
        start = period.start(end)
        async with self.repository.session.begin():
            usage = await self.repository.usage(start, end, provider, provider_id)
        return UsageSummary(
            period=period, start=start, end=end, provider=provider, provider_id=provider_id, **usage.model_dump(),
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
            if data.model_profile_id is not None:
                changes = await self._profile_settings(data.model_profile_id)
            else:
                changes = data.model_dump(exclude_unset=True, exclude={"agent_profile_ids", "fallback_profile_ids"})
                if entity.model_profile is not None and changes:
                    if data.model_provider is None or data.model_name is None:
                        raise ProfileConflictError("Specify both provider and model to replace a profile")
                    changes["model_profile"] = None
            if data.agent_profile_ids is not None:
                changes["agent_profiles"] = await self._agent_profiles(data.agent_profile_ids)
            if data.fallback_profile_ids is not None:
                changes["fallback_profiles"] = await self._fallback_profiles(data.fallback_profile_ids)
            self._validate_routes(
                changes.get("model_provider", entity.model_provider), changes.get("model_profile", entity.model_profile),
                changes.get("agent_profiles", entity.agent_profiles), changes.get("fallback_profiles", entity.fallback_profiles),
            )
            updated = await self.repository.update(entity, changes)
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
