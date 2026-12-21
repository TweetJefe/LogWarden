import asyncio
import logging
from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import partial
from typing import NamedTuple
from uuid import UUID

from pydantic import SecretStr
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from logwarden.core.config import DEFAULT_AUTO_INVESTIGATIONS_PER_HOUR
from logwarden.evidence.api import api_error
from logwarden.evidence.exceptions import EvidenceConflictError
from logwarden.evidence.repository import EvidenceRepository
from logwarden.evidence.schemas import EvidenceResponse
from logwarden.evidence.service import EvidenceService
from logwarden.integrations.git import GitClient
from logwarden.integrations.log_source import LogSourceClient
from logwarden.investigations.agents.api_analyst import analyze_api
from logwarden.investigations.agents.contracts import Analyst
from logwarden.investigations.agents.git_analyst import analyze_git
from logwarden.investigations.agents.investigator import analyze_root_cause
from logwarden.investigations.agents.log_analyst import analyze_logs
from logwarden.investigations.cost_budget import CostBudget, CostChange, PeriodLimits
from logwarden.investigations.exceptions import ReportGenerationError
from logwarden.investigations.workflow import run_investigation
from logwarden.investigations.investigation_status import InvestigationStatus as Status
from logwarden.investigations.metrics import AnalysisTrace
from logwarden.investigations.models import Investigation
from logwarden.investigations.schemas import InvestigationErrorLine, InvestigationResult
from logwarden.logs.enums import LogLevel
from logwarden.logs.schemas import LogEntry
from logwarden.notifications.enums import NotificationKind
from logwarden.notifications.models import Notification
from logwarden.workers.spend import apply_period_cost

logger = logging.getLogger(__name__)
LEASE_DURATION = timedelta(minutes=5)
AUTO_RATE_LOCK = int.from_bytes(b"LWAIRate", "big")
AUTOMATIC_OPENROUTER = and_(
    Investigation.triggered_at.is_not(None),
    func.lower(Investigation.model_provider) == "openrouter",
)


def analyze_snapshot(snapshot: EvidenceResponse) -> InvestigationResult:
    errors = []
    api_errors = []
    for line in snapshot.lines:
        entry = LogEntry.model_validate_json(line.raw_line)
        observation = api_error(entry, line.line_number)
        if observation is not None:
            api_errors.append(observation)
        if entry.level in (LogLevel.ERROR, LogLevel.CRITICAL):
            errors.append(InvestigationErrorLine(
                line_number=line.line_number, level=entry.level.value, message=entry.message,
            ))
    return InvestigationResult(analyzed_lines=len(snapshot.lines), errors=errors, api_errors=tuple(api_errors))


class ClaimedRun(NamedTuple):
    investigation_id: UUID
    lease_until: datetime
    provider: str
    model_name: str
    incident_id: UUID
    cost_limit: Decimal | None
    accounted_cost: Decimal


async def has_auto_capacity(session: AsyncSession, limit: int) -> bool:
    if limit <= 0:
        return False
    await session.execute(select(func.pg_advisory_xact_lock(AUTO_RATE_LOCK)))
    starts = await session.scalar(
        select(func.count()).select_from(Investigation).where(
            AUTOMATIC_OPENROUTER,
            Investigation.started_at > func.statement_timestamp() - timedelta(hours=1),
        )
    )
    return starts < limit


async def claim_next(
    session: AsyncSession, max_cost: Decimal | None = None, *,
    max_auto_per_hour: int = DEFAULT_AUTO_INVESTIGATIONS_PER_HOUR,
) -> ClaimedRun | None:
    async with session.begin():
        needs_slot = and_(AUTOMATIC_OPENROUTER, Investigation.status == Status.PENDING)
        statement = (
            select(Investigation, needs_slot)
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
        candidate = (await session.execute(statement)).one_or_none()
        if candidate is None:
            return None
        run, limited = candidate
        if limited and not await has_auto_capacity(session, max_auto_per_hour):
            run = await session.scalar(statement.where(~needs_slot))
            if run is None:
                return None
        now = await session.scalar(select(func.clock_timestamp()))
        run.started_at = run.started_at or now
        run.status = Status.RUNNING
        run.lease_until = now + LEASE_DURATION
        if run.model_provider.casefold() == "openrouter" and max_cost is not None:
            run.cost_limit = max_cost if run.cost_limit is None else min(max_cost, run.cost_limit)
        return ClaimedRun(
            run.id, run.lease_until, run.model_provider, run.model_name, run.incident_id,
            run.cost_limit, run.accounted_cost,
        )


async def save_cost(
    sessions: async_sessionmaker, claim: ClaimedRun, change: CostChange,
) -> date | None:
    async with sessions.begin() as session:
        saved = await session.scalar(
            update(Investigation)
            .where(
                Investigation.id == claim.investigation_id,
                Investigation.lease_until == claim.lease_until,
                Investigation.lease_until > func.clock_timestamp(),
            )
            .values(accounted_cost=change.total)
            .returning(Investigation.id)
        )
        if saved is None:
            raise ReportGenerationError("Срок выполнения задания истёк.")
        if change.periods.enabled:
            return await apply_period_cost(session, change)
        return None


async def process_one(
    sessions: async_sessionmaker, source: LogSourceClient, *, openrouter_api_key: SecretStr | None = None,
    git_client: GitClient | None = None, git_analysis_enabled: bool = False,
    api_analysis_enabled: bool = False, root_cause_analysis_enabled: bool = False,
    max_http_attempts: int | None = None, max_output_tokens: int | None = None,
    max_input_bytes: int | None = None, run_timeout_seconds: int | None = None,
    max_cost: Decimal | None = None, prompt_price: int = 1, completion_price: int = 5,
    max_daily_cost: Decimal | None = None, max_monthly_cost: Decimal | None = None,
    max_auto_per_hour: int = DEFAULT_AUTO_INVESTIGATIONS_PER_HOUR,
) -> None:
    async with sessions() as session:
        claim = await claim_next(session, max_cost, max_auto_per_hour=max_auto_per_hour)
        if claim is None:
            return
        investigation_id, lease_until = claim.investigation_id, claim.lease_until
        analysis = None
        error = None
        try:
            evidence = EvidenceService(EvidenceRepository(session), source)
            snapshot = await evidence.capture(investigation_id, occurred_at=None)
            analysis = analyze_snapshot(snapshot)
            if git_client is not None:
                occurred_at = snapshot.window_start + (snapshot.window_end - snapshot.window_start) / 2
                analysis.git = await asyncio.to_thread(git_client.capture, snapshot.service_name, occurred_at)
            if claim.provider.casefold() == "openrouter":
                analyze = partial(analyze_logs, model_name=claim.model_name, api_key=openrouter_api_key)
                git_analyzer = None
                if git_analysis_enabled and analysis.git is not None:
                    git_analyzer = partial(analyze_git, model_name=claim.model_name, api_key=openrouter_api_key)
                api_analyzer = None
                if api_analysis_enabled:
                    api_analyzer = partial(analyze_api, model_name=claim.model_name, api_key=openrouter_api_key)
                root_cause_analyzer = None
                if root_cause_analysis_enabled:
                    root_cause_analyzer = partial(
                        analyze_root_cause, model_name=claim.model_name, api_key=openrouter_api_key,
                    )
                cost_budget = None
                periods = PeriodLimits(day=max_daily_cost, month=max_monthly_cost)
                if claim.cost_limit is not None or periods.enabled:
                    cost_budget = CostBudget(
                        limit=claim.cost_limit, accounted=claim.accounted_cost,
                        prompt_price=prompt_price, completion_price=completion_price,
                        save=partial(save_cost, sessions, claim), periods=periods,
                    )
                trace = AnalysisTrace(
                    cost_budget=cost_budget,
                    max_http_attempts=max_http_attempts, max_output_tokens=max_output_tokens,
                    max_input_bytes=max_input_bytes, run_timeout_seconds=run_timeout_seconds,
                )
                try:
                    state = await run_investigation(
                        snapshot, analyze, incident_id=claim.incident_id, git_analyzer=git_analyzer,
                        git_evidence=analysis.git.commits if analysis.git else (),
                        api_evidence=analysis.api_errors, api_analyzer=api_analyzer,
                        root_cause_analyzer=root_cause_analyzer, trace=trace,
                    )
                finally:
                    analysis.agent_metrics = trace.snapshot()
                analysis.report = state.require_report()
                analysis.final_report = state.final_report
                analysis.root_cause_analysis = state.root_cause_analysis
                results = {item.agent: item for item in state.results}
                analysis.git_analysis = results.get(Analyst.GIT)
                analysis.api_analysis = results.get(Analyst.API)
        except (EvidenceConflictError, ReportGenerationError) as exc:
            error = str(exc)
        except Exception:
            logger.exception("Could not process investigation %s", investigation_id)
            error = "An unexpected error occurred during investigation"

        # A recovered task owns a different lease. A late worker cannot overwrite its result.
        async with session.begin():
            incident_id = await session.scalar(
                update(Investigation)
                .where(Investigation.id == investigation_id, Investigation.lease_until == lease_until)
                .values(
                    status=Status.FAILED if error else Status.COMPLETED, finished_at=func.clock_timestamp(),
                    lease_until=None, error_message=error,
                    result=analysis.model_dump(mode="json") if analysis is not None else None,
                )
                .returning(Investigation.incident_id)
            )
            if incident_id is not None:
                kind = NotificationKind.INVESTIGATION_FAILED if error else NotificationKind.INVESTIGATION_COMPLETED
                session.add(Notification(kind=kind, incident_id=incident_id, investigation_id=investigation_id))
