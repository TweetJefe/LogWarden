from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from logwarden.investigations.investigation_status import InvestigationSource
from logwarden.investigations.models import Investigation
from logwarden.investigations.usage import AgentUsage, ModelUsage, UsageTotals


USAGE_QUERY = text("""
    WITH runs AS (
        SELECT id, model_provider, model_name, status, triggered_at IS NOT NULL AS automatic,
               result ->> 'fallback_reason' IS NOT NULL AS local_fallback,
               result -> 'agent_metrics' AS metrics
        FROM investigations
        WHERE coalesce(uses_openrouter, lower(model_provider) = 'openrouter')
          AND status IN ('completed', 'failed')
          AND finished_at >= :start AND finished_at < :end
    ), steps AS (
        SELECT id, coalesce(step ->> 'model_name', model_name) AS model_name, status, automatic,
               local_fallback, metrics -> 'steps' IS NULL AS missing_metrics,
               step ->> 'stage' AS stage,
               CAST(step ->> 'http_attempts' AS bigint) AS attempts,
               CAST(step -> 'cost' ->> 'attempts' AS bigint) AS priced,
               CAST(step -> 'cost' ->> 'credits' AS numeric) AS credits,
               CAST(step ->> 'input_tokens' AS bigint) AS tokens_in,
               CAST(step ->> 'output_tokens' AS bigint) AS tokens_out
        FROM runs
        LEFT JOIN LATERAL json_array_elements(metrics -> 'steps') AS items(step)
            ON step ->> 'stage' <> 'report' AND step ->> 'status' <> 'skipped'
        WHERE lower(coalesce(step ->> 'model_provider', model_provider)) = 'openrouter'
    )
    SELECT model_name, stage,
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
    GROUP BY GROUPING SETS ((), (model_name), (stage))
    HAVING grouping(stage) = 1 OR stage IS NOT NULL
    ORDER BY reported_credits DESC NULLS LAST, model_name, stage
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
        self, start: datetime, end: datetime,
    ) -> tuple[UsageTotals, list[ModelUsage], list[AgentUsage]]:
        rows = await self.session.execute(USAGE_QUERY, {"start": start, "end": end})
        models, agents = [], []
        for row in rows.mappings():
            if row["model_name"] is not None:
                models.append(ModelUsage.model_validate(row))
            elif row["stage"] is not None:
                agents.append(AgentUsage.model_validate(row))
            else:
                totals = UsageTotals.model_validate(row)
        return totals, models, agents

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
