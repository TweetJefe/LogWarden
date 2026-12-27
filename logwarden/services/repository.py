from datetime import datetime
from uuid import UUID

from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from logwarden.detection.models import DetectionRule
from logwarden.incidents.models import Incident
from logwarden.monitoring.models import LogCursor
from logwarden.services.models import Service, ServiceDeployment
from logwarden.services.schemas import ServiceFilters


class ServiceRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get(self, service_id: UUID, *, lock: bool = False) -> Service | None:
        return await self.session.get(Service, service_id, with_for_update=lock, populate_existing=True)

    async def matches(self, *, service_id: UUID | None, name: str | None) -> list[Service]:
        condition = Service.id == service_id if service_id is not None else Service.name == name
        statement = (
            select(Service).where(condition).order_by(Service.id).limit(2)
            .with_for_update(read=True).execution_options(populate_existing=True)
        )
        return list(await self.session.scalars(statement))

    async def deployments(
        self, service_id: UUID, *, at: datetime | None = None, limit: int = 1, offset: int = 0,
    ) -> list[ServiceDeployment]:
        statement = select(ServiceDeployment).where(ServiceDeployment.service_id == service_id)
        if at is not None:
            statement = statement.where(
                ServiceDeployment.deployed_at <= at,
                or_(ServiceDeployment.detached_at.is_(None), ServiceDeployment.detached_at > at),
            )
        statement = statement.order_by(ServiceDeployment.deployed_at.desc()).limit(limit).offset(offset)
        return list(await self.session.scalars(statement))

    async def deployment_at(self, service_id: UUID, deployed_at: datetime) -> ServiceDeployment | None:
        return await self.session.get(ServiceDeployment, (service_id, deployed_at))

    async def detach_deployments(self, service_id: UUID, at: datetime) -> None:
        await self.session.execute(
            update(ServiceDeployment)
            .where(ServiceDeployment.service_id == service_id, ServiceDeployment.detached_at.is_(None))
            .values(detached_at=at)
        )

    async def add_deployment(self, deployment: ServiceDeployment) -> None:
        self.session.add(deployment)
        await self.session.flush()

    async def get_cursor(self, service_id: UUID) -> LogCursor | None:
        return await self.session.get(LogCursor, service_id)

    async def reset_cursor(self, service_id: UUID) -> None:
        await self.session.execute(delete(LogCursor).where(LogCursor.service_id == service_id))
        await self.session.execute(
            update(DetectionRule)
            .where(DetectionRule.service_id == service_id)
            .values(matched_at=[], last_group_id=None, last_triggered_at=None),
        )

    async def has_incidents(self, service_id: UUID) -> bool:
        statement = select(Incident.id).where(Incident.service_id == service_id).limit(1)
        return await self.session.scalar(statement) is not None

    async def list_services(self, filters: ServiceFilters) -> list[Service]:
        statement = select(Service)
        if filters.search is not None:
            statement = statement.where(Service.name.icontains(filters.search, autoescape=True))
        if filters.environment is not None:
            statement = statement.where(Service.environment == filters.environment)
        if filters.is_monitoring_enabled is not None:
            statement = statement.where(Service.is_monitoring_enabled.is_(filters.is_monitoring_enabled))
        if filters.auto_investigation is not None:
            statement = statement.where(Service.auto_investigation.is_(filters.auto_investigation))
        statement = (
            statement.order_by(Service.created_at.desc(), Service.id.desc())
            .limit(filters.limit).offset(filters.offset)
        )
        return list(await self.session.scalars(statement))

    async def save(self, service: Service) -> None:
        self.session.add(service)
        await self.session.flush()
        await self.session.refresh(service)

    async def delete(self, service: Service) -> None:
        await self.session.delete(service)
        await self.session.flush()
