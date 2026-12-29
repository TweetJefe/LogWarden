import asyncio
import logging
from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import partial
from typing import NamedTuple
from uuid import UUID

from pydantic import SecretStr
from sqlalchemy import and_, false, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from logwarden.core.config import (
    DEFAULT_AGENT_OUTPUT_TOKENS, DEFAULT_AGENT_TIMEOUT_SECONDS, DEFAULT_AUTO_INVESTIGATIONS_PER_HOUR,
    DEFAULT_CONCURRENT_INVESTIGATIONS, DEFAULT_OLLAMA_BASE_URL,
)
from logwarden.evidence.api import api_error
from logwarden.evidence.code_search import query_from_frames
from logwarden.evidence.exceptions import EvidenceConflictError
from logwarden.evidence.items import GitEvidence
from logwarden.evidence.repository import EvidenceRepository
from logwarden.evidence.schemas import EvidenceResponse
from logwarden.evidence.service import EvidenceService
from logwarden.evidence.stack_trace import stack_trace
from logwarden.integrations.git import MAX_COMMITS, GitClient
from logwarden.integrations.log_source import LogSourceClient
from logwarden.integrations.openai_compatible import OpenAICompatibleAdapter
from logwarden.investigations.agents.api_analyst import analyze_api
from logwarden.investigations.agents.code_analyst import analyze_code
from logwarden.investigations.agents.code_tools import CodeToolSource
from logwarden.investigations.agents.contracts import Analyst
from logwarden.investigations.agents.git_analyst import analyze_git
from logwarden.investigations.agents.investigator import analyze_root_cause
from logwarden.investigations.agents.log_analyst import analyze_logs
from logwarden.investigations.cost_budget import CostBudget, CostChange, PeriodLimits
from logwarden.investigations.exceptions import ReportGenerationError
from logwarden.investigations.workflow import run_investigation
from logwarden.investigations.investigation_status import InvestigationStatus as Status
from logwarden.investigations.metrics import AnalysisTrace, Stage
from logwarden.investigations.models import Investigation
from logwarden.investigations.schemas import GitRevision, InvestigationErrorLine, InvestigationResult
from logwarden.logs.enums import LogLevel
from logwarden.logs.schemas import LogEntry
from logwarden.notifications.enums import NotificationKind
from logwarden.notifications.models import Notification
from logwarden.providers.privacy import ExternalProviderBlocked, ProviderPrivacy
from logwarden.workers.fallback import route_analyzer
from logwarden.workers.providers import resolve_agent_models
from logwarden.workers.spend import BudgetRefusal, apply_period_cost, notify_budget

logger = logging.getLogger(__name__)
LEASE_DURATION = timedelta(minutes=5)
LEASE_GRACE = timedelta(minutes=1)
OPENROUTER_CLAIM_LOCK = int.from_bytes(b"LWAIRate", "big")
MODEL_STAGES = (Stage.LOG, Stage.GIT, Stage.API, Stage.CODE, Stage.INVESTIGATOR)


def openrouter_run(stages: tuple[Stage, ...]):
    backup = Investigation.fallback_profiles.contains([{"provider_type": "openrouter"}])
    return or_(func.coalesce(backup, False), *(
        func.coalesce(
            Investigation.agent_profiles[stage.value]["provider_type"].as_string(),
            func.lower(Investigation.model_provider),
        ) == "openrouter"
        for stage in stages
    ))


OPENROUTER_RUN = func.coalesce(Investigation.uses_openrouter, openrouter_run(MODEL_STAGES))
AUTOMATIC_OPENROUTER = and_(OPENROUTER_RUN, Investigation.triggered_at.is_not(None))


def analyze_snapshot(snapshot: EvidenceResponse) -> InvestigationResult:
    errors = []
    api_errors = []
    traces = []
    for line in snapshot.lines:
        entry = LogEntry.model_validate_json(line.raw_line)
        trace = stack_trace(entry, line.line_number)
        if trace is not None:
            traces.append(trace)
        observation = api_error(entry, line.line_number)
        if observation is not None:
            api_errors.append(observation)
        if entry.level in (LogLevel.ERROR, LogLevel.CRITICAL):
            errors.append(InvestigationErrorLine(
                line_number=line.line_number, level=entry.level.value, message=entry.message,
            ))
    return InvestigationResult(
        analyzed_lines=len(snapshot.lines), errors=errors, api_errors=tuple(api_errors), stack_traces=tuple(traces),
    )


class ClaimedRun(NamedTuple):
    investigation_id: UUID
    lease_until: datetime
    lease_deadline: float
    provider: str
    model_name: str
    incident_id: UUID
    cost_limit: Decimal | None
    accounted_cost: Decimal
    model_profile: dict | None = None
    agent_profiles: dict | None = None
    provider_costs: dict[str, str] | None = None
    fallback_profiles: list[dict] | None = None
    local_only: bool = False


async def has_openrouter_capacity(session: AsyncSession, limit: int) -> bool:
    if limit <= 0:
        return False
    await session.execute(select(func.pg_advisory_xact_lock(OPENROUTER_CLAIM_LOCK)))
    active = await session.scalar(
        select(func.count()).select_from(Investigation).where(
            OPENROUTER_RUN,
            Investigation.queued_at.is_not(None),
            Investigation.status == Status.RUNNING,
            Investigation.lease_until > func.statement_timestamp(),
        )
    )
    return active < limit


async def has_auto_capacity(session: AsyncSession, limit: int) -> bool:
    if limit <= 0:
        return False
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
    max_concurrent: int = DEFAULT_CONCURRENT_INVESTIGATIONS,
    stages: tuple[Stage, ...] = MODEL_STAGES, local_only: bool = False,
    run_timeout_seconds: int | None = None,
) -> ClaimedRun | None:
    async with session.begin():
        uses_router = false() if local_only else and_(~Investigation.local_only, openrouter_run(stages))
        statement = (
            select(Investigation, uses_router)
            .where(
                Investigation.queued_at.is_not(None),
                or_(
                    Investigation.status == Status.PENDING,
                    and_(Investigation.status == Status.RUNNING, Investigation.lease_until <= func.statement_timestamp()),
                ),
            )
            .order_by(Investigation.queued_at, Investigation.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        row = (await session.execute(statement)).first()
        if row is None:
            return None
        run, is_openrouter = row
        if is_openrouter:
            if not await has_openrouter_capacity(session, max_concurrent):
                row = (await session.execute(statement.where(~uses_router))).first()
            elif run.triggered_at is not None and run.status == Status.PENDING:
                if not await has_auto_capacity(session, max_auto_per_hour):
                    new_auto = and_(
                        uses_router, Investigation.triggered_at.is_not(None), Investigation.status == Status.PENDING,
                    )
                    row = (await session.execute(statement.where(~new_auto))).first()
            if row is None:
                return None
            run, is_openrouter = row
        duration = LEASE_DURATION
        if run_timeout_seconds is not None:
            duration = max(duration, timedelta(seconds=run_timeout_seconds) + LEASE_GRACE)
        lease_deadline = asyncio.get_running_loop().time() + duration.total_seconds()
        now = await session.scalar(select(func.clock_timestamp()))
        run.started_at = run.started_at or now
        run.status = Status.RUNNING
        run.local_only = run.local_only or local_only
        run.uses_openrouter = is_openrouter
        run.lease_until = now + duration
        if is_openrouter and max_cost is not None:
            run.cost_limit = max_cost if run.cost_limit is None else min(max_cost, run.cost_limit)
        return ClaimedRun(
            run.id, run.lease_until, lease_deadline, run.model_provider, run.model_name, run.incident_id,
            run.cost_limit, run.accounted_cost, run.model_profile, run.agent_profiles, run.provider_costs,
            run.fallback_profiles, run.local_only,
        )


async def save_cost(
    sessions: async_sessionmaker, claim: ClaimedRun, change: CostChange,
) -> date | None:
    async with sessions() as session:
        values = {"accounted_cost": change.total}
        if change.provider_costs is not None:
            values["provider_costs"] = change.provider_costs
        saved = await session.scalar(
            update(Investigation)
            .where(
                Investigation.id == claim.investigation_id,
                Investigation.lease_until == claim.lease_until,
                Investigation.lease_until > func.clock_timestamp(),
            )
            .values(**values)
            .returning(Investigation.id)
        )
        if saved is None:
            raise ReportGenerationError("The job deadline expired.")
        result = await apply_period_cost(session, change) if change.periods.enabled else None
        if isinstance(result, BudgetRefusal):
            await session.rollback()
            async with session.begin():
                await notify_budget(
                    session, result.error.scope, result.start, result.limit, result.used, requested=result.requested,
                )
            raise result.error
        await session.commit()
        return result


async def capture_git(snapshot: EvidenceResponse, analysis: InvestigationResult, client: GitClient) -> None:
    occurred_at = snapshot.window_start + (snapshot.window_end - snapshot.window_start) / 2
    context = snapshot.git_context
    if context is None:
        analysis.git = await asyncio.to_thread(client.capture, snapshot.service_name, occurred_at)
        return
    if context.deployment is None:
        analysis.git_revision = GitRevision(status="unknown")
        return
    analysis.git = await asyncio.to_thread(client.capture_deployment, context, occurred_at)
    analysis.git_revision = GitRevision(
        status="verified" if analysis.git.status == "available" else "unavailable",
        commit_sha=context.deployment.commit_sha, deployed_at=context.deployment.deployed_at,
    )
    if context.previous_deployment is not None:
        analysis.git_diff = await asyncio.to_thread(client.capture_diff, context)
    if analysis.stack_traces and analysis.git_revision.status == "verified":
        analysis.code_context = await asyncio.to_thread(
            client.capture_code, context, analysis.stack_traces, analysis.git_diff,
        )
    diff = analysis.git_diff
    code = analysis.code_context
    if code and code.locations:
        query = query_from_frames(code, analysis.stack_traces)
        if query:
            analysis.code_search = await asyncio.to_thread(
                client.search_code, context, query, preferred_paths=tuple(location.path for location in code.locations),
            )
    has_evidence = (diff and diff.files) or (code and any(location.preview for location in code.locations))
    sha = context.deployment.commit_sha
    if has_evidence and not any(item.commit_sha == sha for item in analysis.git.commits):
        deployed = GitEvidence(commit_sha=sha, summary="Deployed revision")
        commits = (deployed, *analysis.git.commits)
        analysis.git = analysis.git.model_copy(update={
            "commits": commits[:MAX_COMMITS], "truncated": analysis.git.truncated or len(commits) > MAX_COMMITS,
        })


async def process_one(
    sessions: async_sessionmaker, source: LogSourceClient, *, openrouter_api_key: SecretStr | None = None,
    provider_encryption_key: SecretStr | None = None, privacy: ProviderPrivacy = ProviderPrivacy(),
    ollama_base_url: str = DEFAULT_OLLAMA_BASE_URL,
    openai_compatible: OpenAICompatibleAdapter | None = None,
    git_client: GitClient | None = None, git_analysis_enabled: bool = False, code_analysis_enabled: bool = False,
    api_analysis_enabled: bool = False, root_cause_analysis_enabled: bool = False,
    max_http_attempts: int | None = None, max_output_tokens: int | None = None,
    agent_timeout_seconds: int = DEFAULT_AGENT_TIMEOUT_SECONDS,
    agent_default_output_tokens: int = DEFAULT_AGENT_OUTPUT_TOKENS,
    max_input_bytes: int | None = None, run_timeout_seconds: int | None = None,
    max_cost: Decimal | None = None, prompt_price: int = 1, completion_price: int = 5,
    local_fallback: bool = True, budget_warning_percent: int = 80,
    max_daily_cost: Decimal | None = None, max_monthly_cost: Decimal | None = None,
    max_auto_per_hour: int = DEFAULT_AUTO_INVESTIGATIONS_PER_HOUR,
    max_concurrent: int = DEFAULT_CONCURRENT_INVESTIGATIONS,
) -> None:
    stages = (Stage.LOG,)
    if git_analysis_enabled and git_client is not None:
        stages += (Stage.GIT,)
    if api_analysis_enabled:
        stages += (Stage.API,)
    if code_analysis_enabled and git_client is not None and git_client.include_context:
        stages += (Stage.CODE,)
    if root_cause_analysis_enabled:
        stages += (Stage.INVESTIGATOR,)
    async with sessions() as session:
        claim = await claim_next(
            session, max_cost, max_auto_per_hour=max_auto_per_hour, max_concurrent=max_concurrent, stages=stages,
            local_only=privacy.local_only, run_timeout_seconds=run_timeout_seconds,
        )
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
                await capture_git(snapshot, analysis, git_client)
            code_source = None
            has_snippets = (
                analysis.git_revision and analysis.git_revision.status == "verified" and analysis.code_context
                and any(location.preview for location in analysis.code_context.locations)
            )
            has_patch = analysis.git_diff and any(hunk.preview for file in analysis.git_diff.files for hunk in file.hunks)
            if git_client and snapshot.git_context and (has_snippets or has_patch):
                code_source = CodeToolSource(git_client, snapshot.git_context)
            if not has_snippets or code_source is None:
                stages = tuple(stage for stage in stages if stage != Stage.CODE)
            models, fallbacks = await resolve_agent_models(
                session, agent_default_output_tokens=agent_default_output_tokens, agent_timeout_seconds=agent_timeout_seconds,
                stages=stages, provider=claim.provider, model_name=claim.model_name,
                model_profile=claim.model_profile, agent_profiles=claim.agent_profiles,
                fallback_profiles=claim.fallback_profiles, privacy=privacy.for_run(claim.local_only),
                openrouter_api_key=openrouter_api_key, ollama_base_url=ollama_base_url,
                openai_compatible=openai_compatible, provider_encryption_key=provider_encryption_key,
            )
            if models:
                routes = {stage: (model.provider.casefold(), model.model_name) for stage, model in models.items()}
                connections = {stage: model.connection for stage, model in models.items() if model.connection is not None}
                candidates = (*models.values(), *fallbacks)
                is_openrouter = any(model.provider.casefold() == "openrouter" for model in candidates)
                cost_budget = None
                periods = PeriodLimits(
                    day=max_daily_cost, month=max_monthly_cost, warning_percent=budget_warning_percent,
                )
                global_cost = claim.cost_limit is not None or periods.enabled
                capped = any(
                    model.connection is not None and model.connection.max_cost_per_run is not None for model in candidates
                )
                if is_openrouter and (global_cost or capped):
                    cost_budget = CostBudget(
                        limit=claim.cost_limit, accounted=claim.accounted_cost, connection_only=not global_cost,
                        provider_costs=claim.provider_costs or {},
                        prompt_price=prompt_price, completion_price=completion_price,
                        save=partial(save_cost, sessions, claim), periods=periods,
                    )
                trace = AnalysisTrace(
                    cost_budget=cost_budget, stage_models=routes, stage_connections=connections,
                    max_http_attempts=max_http_attempts, max_output_tokens=max_output_tokens,
                    max_input_bytes=max_input_bytes, run_timeout_seconds=run_timeout_seconds,
                ) if is_openrouter else AnalysisTrace(stage_models=routes, stage_connections=connections)

                def route(analyzer, stage: Stage):
                    return route_analyzer(analyzer, stage, trace, models[stage], fallbacks) if stage in models else None

                analyze = route(analyze_logs, Stage.LOG)
                code_analyzer = None
                if code_source and Stage.CODE in models:
                    code_analyzer = route(partial(analyze_code, source=code_source), Stage.CODE)
                git_analyzer = None
                if analysis.git is not None:
                    git_call = analyze_git
                    if code_source and (has_patch or code_analyzer is None):
                        git_call = partial(analyze_git, source=code_source)
                    git_analyzer = route(git_call, Stage.GIT)
                api_analyzer = route(analyze_api, Stage.API)
                root_cause_analyzer = route(analyze_root_cause, Stage.INVESTIGATOR)
                if asyncio.get_running_loop().time() >= claim.lease_deadline:
                    raise ReportGenerationError("The job deadline expired.")
                lease_timeout = asyncio.timeout_at(claim.lease_deadline)
                try:
                    async with lease_timeout:
                        state = await run_investigation(
                            snapshot, analyze, incident_id=claim.incident_id, git_analyzer=git_analyzer,
                            git_evidence=analysis.git.commits if analysis.git else (),
                            git_diff=analysis.git_diff, code_context=analysis.code_context, code_analyzer=code_analyzer,
                            api_evidence=analysis.api_errors, api_analyzer=api_analyzer,
                            root_cause_analyzer=root_cause_analyzer, trace=trace,
                            local_fallback=is_openrouter and local_fallback,
                        )
                except TimeoutError:
                    if not lease_timeout.expired():
                        raise
                    raise ReportGenerationError("The job deadline expired.") from None
                finally:
                    analysis.agent_metrics = trace.snapshot()
                    analysis.generation_attempts = tuple(trace.generation_attempts)
                analysis.fallback_reason = state.fallback_reason
                analysis.report = state.require_report()
                analysis.final_report = state.final_report
                analysis.root_cause_analysis = state.root_cause_analysis
                results = {item.agent: item for item in state.results}
                analysis.git_analysis = results.get(Analyst.GIT)
                analysis.code_analysis = results.get(Analyst.CODE)
                if analysis.code_analysis is not None:
                    analysis.verified_code_evidence = state.cited_code()
                analysis.api_analysis = results.get(Analyst.API)
        except (EvidenceConflictError, ReportGenerationError, ExternalProviderBlocked) as exc:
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
