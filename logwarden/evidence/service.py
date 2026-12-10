from datetime import datetime, timezone
from uuid import UUID

from starlette.concurrency import run_in_threadpool

from logwarden.evidence.collector import WINDOW_RADIUS, select_lines
from logwarden.evidence.exceptions import EvidenceConflictError, EvidenceNotFoundError
from logwarden.evidence.models import Evidence
from logwarden.evidence.repository import EvidenceRepository
from logwarden.evidence.schemas import EvidenceLine, EvidenceResponse
from logwarden.integrations.log_source import LogSourceClient
from logwarden.investigations.exceptions import InvestigationNotFoundError
from logwarden.logs.exceptions import LogParseError, LogSourceError


class EvidenceService:
    def __init__(self, repository: EvidenceRepository, source: LogSourceClient):
        self.repository = repository
        self.source = source

    def _read_lines(self, service_name: str, center: datetime) -> tuple[int, list[EvidenceLine]]:
        return select_lines(self.source.read(service_name), service_name, center)

    async def get(self, investigation_id: UUID) -> EvidenceResponse:
        async with self.repository.session.begin():
            snapshot = await self.repository.get(investigation_id)
            if snapshot is None:
                raise EvidenceNotFoundError("No evidence snapshot for this investigation")
            return EvidenceResponse.model_validate(snapshot)

    async def capture(self, investigation_id: UUID, occurred_at: datetime | None) -> EvidenceResponse:
        async with self.repository.session.begin():
            # Serialize captures for this investigation, including the first one.
            incident = await self.repository.get_incident_and_lock_investigation(investigation_id)
            if incident is None:
                raise InvestigationNotFoundError(investigation_id)
            existing = await self.repository.get(investigation_id)
            if existing is not None:
                if occurred_at is not None and occurred_at != existing.window_start + WINDOW_RADIUS:
                    raise EvidenceConflictError("Snapshot already exists for a different time")
                return EvidenceResponse.model_validate(existing)

            try:
                center = (occurred_at or incident.created_at).astimezone(timezone.utc)
                window_start = center - WINDOW_RADIUS
                window_end = center + WINDOW_RADIUS
            except OverflowError as exc:
                raise EvidenceConflictError("Time is outside the supported evidence window") from exc

            try:
                path = self.source.path_for(incident.service_name)
                matched_count, lines = await run_in_threadpool(
                    self._read_lines, incident.service_name, center,
                )
            except (LogParseError, LogSourceError) as exc:
                raise EvidenceConflictError(str(exc)) from exc

            snapshot = Evidence(
                investigation_id=investigation_id, service_name=incident.service_name,
                source_path=path.as_posix(), window_start=window_start, window_end=window_end,
                matched_count=matched_count, lines=[line.model_dump() for line in lines],
            )
            return EvidenceResponse.model_validate(await self.repository.save(snapshot))
