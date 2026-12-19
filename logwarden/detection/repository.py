from uuid import UUID

from sqlalchemy import RowMapping, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from logwarden.detection.models import Detection, DetectionRule
from logwarden.incidents.models import Incident


class RuleRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get(self, service_id: UUID, rule_id: UUID) -> DetectionRule | None:
        statement = select(DetectionRule).where(DetectionRule.service_id == service_id, DetectionRule.id == rule_id)
        return await self.session.scalar(statement)

    async def list_rules(self, service_id: UUID, limit: int, offset: int) -> list[DetectionRule]:
        statement = (
            select(DetectionRule).where(DetectionRule.service_id == service_id)
            .order_by(DetectionRule.id.desc()).limit(limit).offset(offset)
        )
        return list(await self.session.scalars(statement))

    async def enabled(self, service_id: UUID) -> list[DetectionRule]:
        statement = select(DetectionRule).where(
            DetectionRule.service_id == service_id, DetectionRule.is_enabled.is_(True),
        )
        return list(await self.session.scalars(statement))

    async def history(
        self, service_id: UUID, limit: int, offset: int, rule_id: UUID | None, group_id: UUID | None,
    ) -> list[Detection]:
        statement = select(Detection).where(Detection.service_id == service_id)
        if rule_id is not None:
            statement = statement.where(Detection.rule_id == rule_id)
        if group_id is not None:
            statement = statement.where(Detection.group_id == group_id)
        return list(await self.session.scalars(statement.order_by(Detection.id.desc()).limit(limit).offset(offset)))

    async def groups(
        self, service_id: UUID, limit: int, offset: int, rule_id: UUID | None,
    ) -> list[RowMapping]:
        statement = select(
            Detection,
            func.min(Detection.triggered_at).over(partition_by=Detection.group_id).label("first_seen_at"),
            func.count().over(partition_by=Detection.group_id).label("occurrence_count"),
            func.row_number().over(
                partition_by=Detection.group_id, order_by=(Detection.triggered_at.desc(), Detection.id.desc()),
            ).label("position"),
        ).where(Detection.service_id == service_id)
        if rule_id is not None:
            statement = statement.where(Detection.rule_id == rule_id)
        ranked = statement.subquery()
        page = (
            select(ranked, ranked.c.triggered_at.label("last_seen_at"), Incident.id.label("incident_id"))
            .outerjoin(Incident, and_(
                Incident.service_id == ranked.c.service_id, Incident.group_id == ranked.c.group_id,
            ))
            .where(ranked.c.position == 1)
            .order_by(ranked.c.triggered_at.desc(), ranked.c.id.desc())
            .limit(limit).offset(offset)
        )
        return list((await self.session.execute(page)).mappings())

    async def save(self, rule: DetectionRule) -> None:
        self.session.add(rule)
        await self.session.flush()
        await self.session.refresh(rule)

    async def delete(self, rule: DetectionRule) -> None:
        await self.session.delete(rule)
