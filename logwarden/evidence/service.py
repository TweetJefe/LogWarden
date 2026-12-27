from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from starlette.concurrency import run_in_threadpool

from logwarden.evidence.collector import WINDOW_RADIUS, select_lines
from logwarden.evidence.exceptions import EvidenceConflictError, EvidenceNotFoundError
from logwarden.evidence.models import Evidence
from logwarden.evidence.repository import EvidenceRepository
from logwarden.evidence.schemas import EvidenceResponse, GitContext
from logwarden.incidents.models import Incident
from logwarden.integrations.log_source import LogSourceClient
from logwarden.investigations.exceptions import InvestigationNotFoundError
from logwarden.logs.exceptions import LogParseError, LogSourceError
from logwarden.monitoring.reader import read_trigger_log
from logwarden.services.repository import ServiceRepository
from logwarden.services.schemas import DeploymentCreate


class EvidenceService:
    def __init__(self, repository: EvidenceRepository, source: LogSourceClient):
        self.repository = repository
        self.source = source

    async def _source_path(self, incident: Incident) -> Path:
        if incident.service_id is None and incident.service_name in self.source.sources:
            return self.source.path_for(incident.service_name)

        paths = await self.repository.log_paths(incident)
        if len(paths) > 1:
            raise LogSourceError("Multiple environments match this name. Specify service_id on the incident")
        if not paths:
            raise LogSourceError(f"No log source configured for service '{incident.service_name}'")
        return Path(paths[0])

    async def _git_context(self, incident: Incident, center: datetime) -> GitContext | None:
        if incident.service_id is None:
            return None
        services = ServiceRepository(self.repository.session)
        service = await services.get(incident.service_id)
        if service is None or (service.git_repository is None and not service.git_repository_disabled):
            return None
        records = await services.deployments(service.id, at=center, limit=2)
        if not records:
            return GitContext(git_repository=service.git_repository)
        release = records[0]
        previous = None
        if len(records) > 1 and records[1].git_repository == release.git_repository:
            previous = DeploymentCreate.model_validate(records[1], from_attributes=True)
        return GitContext(
            previous_deployment=previous,
            git_repository=release.git_repository,
            deployment=DeploymentCreate.model_validate(release, from_attributes=True),
        )

    async def get(self, investigation_id: UUID) -> EvidenceResponse:
        async with self.repository.session.begin():
            snapshot = await self.repository.get(investigation_id)
            if snapshot is None:
                raise EvidenceNotFoundError("No evidence snapshot for this investigation")
            return EvidenceResponse.model_validate(snapshot)

    async def capture(self, investigation_id: UUID, occurred_at: datetime | None) -> EvidenceResponse:
        async with self.repository.session.begin():
            # Serialize captures for this investigation, including the first one.
            context = await self.repository.get_incident_and_lock_investigation(investigation_id)
            if context is None:
                raise InvestigationNotFoundError(investigation_id)
            incident, run = context
            if run.triggered_at is not None and occurred_at is not None and occurred_at != run.triggered_at:
                raise EvidenceConflictError("Automatic investigation time cannot be changed")
            existing = await self.repository.get(investigation_id)
            if existing is not None:
                if occurred_at is not None and occurred_at != existing.window_start + WINDOW_RADIUS:
                    raise EvidenceConflictError("Snapshot already exists for a different time")
                return EvidenceResponse.model_validate(existing)

            try:
                center = (run.triggered_at or occurred_at or incident.last_seen_at).astimezone(timezone.utc)
                window_start = center - WINDOW_RADIUS
                window_end = center + WINDOW_RADIUS
            except OverflowError as exc:
                raise EvidenceConflictError("Time is outside the supported evidence window") from exc

            try:
                if run.triggered_at is None:
                    path = await self._source_path(incident)
                    entries = self.source.read_path(path)
                else:
                    if run.trigger_log_path is None or run.trigger_offset is None or run.trigger_anchor is None:
                        raise EvidenceConflictError("Automatic investigation has no log position")
                    path = Path(run.trigger_log_path)
                    entries = read_trigger_log(self.source.root, path, run.trigger_offset, run.trigger_anchor)
                matched_count, lines = await run_in_threadpool(select_lines, entries, incident.service_name, center)
                if run.triggered_at is not None and not lines:
                    raise EvidenceConflictError("No matching log lines at the automatic investigation time")
            except (LogParseError, LogSourceError) as exc:
                raise EvidenceConflictError(str(exc)) from exc

            git_context = await self._git_context(incident, center)
            snapshot = Evidence(
                git_context=git_context.model_dump(mode="json") if git_context else None,
                investigation_id=investigation_id, service_name=incident.service_name,
                source_path=path.as_posix(), window_start=window_start, window_end=window_end,
                matched_count=matched_count, lines=[line.model_dump() for line in lines],
            )
            return EvidenceResponse.model_validate(await self.repository.save(snapshot))
