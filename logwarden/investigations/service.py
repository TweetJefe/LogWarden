from datetime import datetime, timezone
from uuid import UUID

from logwarden.core.config import DEFAULT_OLLAMA_BASE_URL, Settings
from logwarden.incidents.exceptions import IncidentNotFoundError
from logwarden.incidents.repository import IncidentRepository
from logwarden.investigations.agents.contracts import AgentResult, AgentStatus, Analyst
from logwarden.investigations.code_validation import valid_report_sources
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
from logwarden.providers.privacy import ProviderPrivacy
from logwarden.providers.repository import ProviderRepository
from logwarden.reports.models import Report


class InvestigationService:
    def __init__(
        self, repository: InvestigationRepository,
        incident_repository: IncidentRepository,
        profiles: ProfileRepository,
        *, providers: ProviderRepository | None = None, settings: Settings | None = None,
    ):
        self.repository = repository
        self.incident_repository = incident_repository
        self.profiles = profiles
        self.providers = providers or ProviderRepository(repository.session)
        self.privacy = settings.provider_privacy if settings else ProviderPrivacy()
        self.default_urls = {
            ProviderType.OLLAMA: settings.ollama_base_url if settings else DEFAULT_OLLAMA_BASE_URL,
            ProviderType.OPENAI_COMPATIBLE: settings.openai_compatible_base_url if settings else None,
        }

    async def _profile_settings(self, profile_id: UUID) -> dict:
        profile = await snapshot_profile(self.profiles, profile_id)
        return profile.investigation_settings()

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

    async def _validate_routes(self, run: Investigation) -> set[ProfileSnapshot]:
        provider = run.model_provider.casefold().replace("_", "-")
        if (run.agent_profiles or run.fallback_profiles) and provider not in ProviderType:
            raise ProfileConflictError("Agent profiles require an LLM provider or a default model profile")
        profiles = list((run.agent_profiles or {}).values())
        if run.model_profile:
            profiles.append(run.model_profile)
        selected = {profile["id"] for profile in profiles}
        if any(profile["id"] in selected for profile in run.fallback_profiles or ()):
            raise ProfileConflictError("A primary profile cannot also be a fallback")
        profiles.extend(run.fallback_profiles or ())
        snapshots = {ProfileSnapshot.model_validate(item) for item in profiles}
        policy = self.privacy.for_run(run.local_only)
        if policy.local_only:
            policy.check_model(provider, run.model_name)
            if not run.model_profile and provider != "local":
                kind = ProviderType(provider)
                default = await self.providers.get_default(kind)
                policy.endpoint(kind, default.base_url if default else self.default_urls[kind])
            for profile in snapshots:
                policy.check_model(profile.provider_type, profile.model_name)
                policy.endpoint(profile.provider_type, profile.base_url)
            run.local_only = True
        return snapshots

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
            entity = Investigation(incident_id=data.incident_id, local_only=data.local_only, **values)
            await self._validate_routes(entity)
            created = await self.repository.create(entity)
            response = InvestigationResponse.model_validate(created)
        return response

    async def start(self, investigation_id: UUID) -> InvestigationResponse:
        async with self.repository.session.begin():
            entity = await self.repository.get_for_update(investigation_id)
            if entity is None:
                raise InvestigationNotFoundError(investigation_id)
            if entity.status == InvestigationStatus.PENDING and entity.queued_at is None:
                for profile in await self._validate_routes(entity):
                    if await self.profiles.active_provider(profile) is None:
                        raise ProfileConflictError("Model profile or provider is no longer available")
                entity.queued_at = datetime.now(timezone.utc)
            return InvestigationResponse.model_validate(entity)

    async def get_by_id(self, investigation_id: UUID) -> InvestigationDetail:
        async with self.repository.session.begin():
            entity = await self.repository.get_by_id(investigation_id)
            if entity is None:
                raise InvestigationNotFoundError(investigation_id)
            detail = InvestigationDetail.model_validate(entity)

        result = detail.result
        if result is None or result.final_report is None or valid_report_sources(result, result.final_report):
            return detail
        failed = AgentResult(
            investigation_id=detail.id, agent=Analyst.CODE, status=AgentStatus.FAILED,
            summary="The saved code citations could not be verified. Other analyses are still available.",
        )
        return detail.model_copy(update={"result": result.model_copy(update={
            "final_report": None, "root_cause_analysis": None, "code_analysis": failed, "verified_code_evidence": (),
        })})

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
                changes = data.model_dump(exclude_unset=True, include={"model_provider", "model_name"})
                if entity.model_profile is not None and changes:
                    if data.model_provider is None or data.model_name is None:
                        raise ProfileConflictError("Specify both provider and model to replace a profile")
                    changes["model_profile"] = None
            if data.agent_profile_ids is not None:
                changes["agent_profiles"] = await self._agent_profiles(data.agent_profile_ids)
            if data.fallback_profile_ids is not None:
                changes["fallback_profiles"] = await self._fallback_profiles(data.fallback_profile_ids)
            if data.local_only is False and entity.local_only:
                raise ProfileConflictError("Local-only mode cannot be disabled for this investigation")
            if data.local_only is not None:
                changes["local_only"] = data.local_only
            updated = await self.repository.update(entity, changes)
            await self._validate_routes(updated)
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
