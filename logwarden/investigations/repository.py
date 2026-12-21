from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from logwarden.investigations.investigation_status import InvestigationSource
from logwarden.investigations.models import Investigation
from logwarden.investigations.usage import (
    AgentUsage, ConnectionUsage, ModelUsage, ProviderUsage, UsageBreakdown, UsageProvider, UsageTotals,
)
from logwarden.providers.configuration import ProviderType


USAGE_QUERY = text("""
    WITH runs AS (
        SELECT id, model_provider, model_name, status, triggered_at IS NOT NULL AS automatic,
               result ->> 'fallback_reason' IS NOT NULL AS local_fallback,
               result -> 'agent_metrics' AS metrics
        FROM investigations
        WHERE status IN ('completed', 'failed')
          AND finished_at >= :start AND finished_at < :end
    ), steps AS (
        SELECT id, coalesce(step ->> 'model_name', model_name) AS model_name, status, automatic,
               lower(replace(coalesce(step ->> 'model_provider', model_provider), '_', '-')) AS model_provider,
               step ->> 'provider_id' AS provider_id,
               CAST(step ->> 'input_bytes' AS bigint) AS input_bytes,
               CAST(step ->> 'accounted_output_tokens' AS bigint) AS accounted_output_tokens,
               step ->> 'status' AS step_status,
               (step ->> 'limit_blocked' = 'true' OR step ->> 'output_limit_blocked' = 'true'
                OR step ->> 'blocked_input_bytes' IS NOT NULL OR step ->> 'blocked_cost' IS NOT NULL) AS blocked,
               local_fallback, metrics -> 'steps' IS NULL AS missing_metrics,
               step ->> 'stage' AS stage,
               CAST(step ->> 'http_attempts' AS bigint) AS attempts,
               CAST(step -> 'cost' ->> 'attempts' AS bigint) AS priced,
               CAST(step -> 'cost' ->> 'credits' AS numeric) AS credits,
               CAST(step ->> 'input_tokens' AS bigint) AS tokens_in,
               CAST(step ->> 'output_tokens' AS bigint) AS tokens_out
        FROM runs
        LEFT JOIN LATERAL json_array_elements(metrics -> 'steps') AS items(step)
            ON step ->> 'stage' <> 'report'
    )
    SELECT model_provider, provider_id, model_name, stage,
           coalesce(sum(input_bytes), 0) AS input_bytes,
           coalesce(sum(accounted_output_tokens), 0) AS accounted_output_tokens,
           count(*) FILTER (WHERE blocked) AS blocked_steps,
           count(DISTINCT id) AS investigations,
           count(DISTINCT id) FILTER (WHERE automatic) AS automatic,
           count(DISTINCT id) FILTER (WHERE status = 'failed') AS failed,
           count(DISTINCT id) FILTER (WHERE local_fallback) AS local_fallbacks,
           count(DISTINCT id) FILTER (WHERE missing_metrics) AS missing_metrics,
           coalesce(sum(attempts), 0) AS http_attempts,
           coalesce(sum(priced), 0) AS priced_attempts,
           sum(credits) AS reported_credits,
           sum(tokens_in) AS input_tokens,
           sum(tokens_out) AS output_tokens,
           count(*) FILTER (WHERE attempts > 0 AND (tokens_in IS NULL OR tokens_out IS NULL)) AS steps_without_tokens
    FROM steps
    WHERE model_provider IN ('openrouter', 'ollama', 'openai-compatible')
      AND (step_status IS DISTINCT FROM 'skipped' OR blocked OR attempts > 0)
      AND (CAST(:provider AS text) = 'all' OR model_provider = :provider)
      AND (CAST(:provider_id AS text) IS NULL OR provider_id = CAST(:provider_id AS text))
    GROUP BY GROUPING SETS ((), (model_provider), (model_provider, provider_id), (model_provider, model_name), (stage))
    HAVING (grouping(stage) = 1 OR stage IS NOT NULL)
       AND (grouping(provider_id) = 1 OR provider_id IS NOT NULL)
       AND (grouping(model_name) = 1 OR model_name IS NOT NULL)
    ORDER BY reported_credits DESC NULLS LAST, model_provider, provider_id, model_name, stage
""")


class InvestigationRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def create(self, investigation: Investigation) -> Investigation:
        self.session.add(investigation)
        await self.session.flush()
        return investigation

    async def get_by_id(self, investigation_id: UUID) -> Investigation | None:
        return await self.session.get(Investigation, investigation_id, populate_existing=True)

    async def get_for_update(self, investigation_id: UUID) -> Investigation | None:
        return await self.session.get(
            Investigation, investigation_id, with_for_update=True, populate_existing=True,
        )

    async def get_investigations(
        self, limit: int, offset: int, incident_id: UUID | None = None,
        source: InvestigationSource | None = None,
    ) -> list[Investigation]:
        statement = select(Investigation).options(defer(Investigation.result))
        if incident_id is not None:
            statement = statement.where(Investigation.incident_id == incident_id)
        if source == InvestigationSource.AUTOMATIC:
            statement = statement.where(Investigation.triggered_at.is_not(None))
        elif source == InvestigationSource.MANUAL:
            statement = statement.where(Investigation.triggered_at.is_(None))
        statement = (
            statement.order_by(Investigation.created_at.desc(), Investigation.id.desc())
            .limit(limit)
            .offset(offset)
        )
        result = await self.session.execute(statement)
        return list(result.scalars().all())

    async def usage(
        self, start: datetime, end: datetime, provider: UsageProvider = ProviderType.OPENROUTER,
        provider_id: UUID | None = None,
    ) -> UsageBreakdown:
        rows = await self.session.execute(USAGE_QUERY, {
            "start": start, "end": end, "provider": provider, "provider_id": str(provider_id) if provider_id else None,
        })
        models, agents, providers, connections = [], [], [], []
        for row in rows.mappings():
            if row["model_name"] is not None:
                models.append(ModelUsage.model_validate(row))
            elif row["stage"] is not None:
                agents.append(AgentUsage.model_validate(row))
            elif row["provider_id"] is not None:
                connections.append(ConnectionUsage.model_validate(row))
            elif row["model_provider"] is not None:
                providers.append(ProviderUsage.model_validate(row))
            else:
                totals = UsageTotals.model_validate(row)
        return UsageBreakdown(
            totals=totals, by_model=models, by_agent=agents, by_provider=providers, by_connection=connections,
        )

    async def update(
        self, investigation: Investigation, changes: dict[str, Any],
    ) -> Investigation:
        for field_name, value in changes.items():
            setattr(investigation, field_name, value)
        await self.session.flush()
        await self.session.refresh(investigation)
        return investigation

    async def delete(self, investigation: Investigation) -> None:
        await self.session.delete(investigation)
        await self.session.flush()
