import logging
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from logwarden.evidence.exceptions import EvidenceConflictError
from logwarden.evidence.repository import EvidenceRepository
from logwarden.evidence.schemas import EvidenceResponse
from logwarden.evidence.service import EvidenceService
from logwarden.integrations.log_source import LogSourceClient
from logwarden.investigations.investigation_status import InvestigationStatus as Status
from logwarden.investigations.models import Investigation
from logwarden.investigations.schemas import InvestigationErrorLine, InvestigationResult
from logwarden.logs.enums import LogLevel
from logwarden.logs.schemas import LogEntry

logger = logging.getLogger(__name__)
LEASE_DURATION = timedelta(minutes=5)


def analyze_snapshot(snapshot: EvidenceResponse) -> InvestigationResult:
    errors = []
    for line in snapshot.lines:
        entry = LogEntry.model_validate_json(line.raw_line)
        if entry.level in (LogLevel.ERROR, LogLevel.CRITICAL):
            errors.append(InvestigationErrorLine(
                line_number=line.line_number, level=entry.level.value, message=entry.message,
            ))
    return InvestigationResult(analyzed_lines=len(snapshot.lines), errors=errors)


async def claim_next(session: AsyncSession) -> tuple[UUID, datetime] | None:
    async with session.begin():
        statement = (
            select(Investigation)
            .where(
                Investigation.queued_at.is_not(None),
                or_(
                    Investigation.status == Status.PENDING,
                    and_(Investigation.status == Status.RUNNING, Investigation.lease_until <= func.now()),
                ),
            )
            .order_by(Investigation.queued_at, Investigation.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        run = await session.scalar(statement)
        if run is None:
            return None
        now = await session.scalar(select(func.now()))
        run.started_at = run.started_at or now
        run.status = Status.RUNNING
        run.lease_until = now + LEASE_DURATION
        return run.id, run.lease_until


async def process_one(sessions: async_sessionmaker, source: LogSourceClient) -> None:
    async with sessions() as session:
        claim = await claim_next(session)
        if claim is None:
            return
        investigation_id, lease_until = claim
        result = None
        error = None
        try:
            evidence = EvidenceService(EvidenceRepository(session), source)
            snapshot = await evidence.capture(investigation_id, occurred_at=None)
            result = analyze_snapshot(snapshot).model_dump()
        except EvidenceConflictError as exc:
            error = str(exc)
        except Exception:
            logger.exception("Could not process investigation %s", investigation_id)
            error = "An unexpected error occurred during investigation"

        # A recovered task owns a different lease. A late worker cannot overwrite its result.
        async with session.begin():
            await session.execute(
                update(Investigation)
                .where(Investigation.id == investigation_id, Investigation.lease_until == lease_until)
                .values(
                    status=Status.FAILED if error else Status.COMPLETED, finished_at=func.now(),
                    lease_until=None, error_message=error, result=result,
                )
            )
