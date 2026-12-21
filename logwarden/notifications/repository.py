from uuid import UUID

from sqlalchemy import and_, func, literal, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from logwarden.auth.permissions import Permission, ROLE_PERMISSIONS
from logwarden.incidents.models import Incident
from logwarden.investigations.models import Investigation
from logwarden.notifications.models import Notification, NotificationRead
from logwarden.notifications.schemas import NotificationFilters
from logwarden.users.schemas import UserResponse


class NotificationRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    @staticmethod
    def _visibility(user: UserResponse):
        condition = Notification.created_at >= user.created_at
        if Permission.AI_USAGE_READ not in ROLE_PERMISSIONS.get(user.role, ()):
            condition = and_(condition, Notification.budget_period.is_(None))
        return condition

    @classmethod
    def _visible(cls, user: UserResponse, *columns):
        return (
            select(*columns)
            .select_from(Notification)
            .outerjoin(NotificationRead, and_(
                NotificationRead.notification_id == Notification.id,
                NotificationRead.user_id == user.id,
            ))
            .where(cls._visibility(user))
        )

    async def list_for(self, user: UserResponse, filters: NotificationFilters):
        statement = (
            self._visible(
                user, Notification.id, Notification.kind, Notification.incident_id,
                Notification.investigation_id, Notification.created_at, NotificationRead.read_at,
                Incident.service_name, Incident.error_code, Notification.budget_period, Notification.budget_start,
                Notification.budget_limit, Notification.budget_used, Notification.budget_requested,
                Investigation.result["fallback_reason"].as_string().is_not(None).label("has_fallback"),
            )
            .outerjoin(Incident, Incident.id == Notification.incident_id)
            .outerjoin(Investigation, Investigation.id == Notification.investigation_id)
            .order_by(Notification.created_at.desc(), Notification.id.desc())
            .limit(filters.limit)
            .offset(filters.offset)
        )
        if filters.unread_only:
            statement = statement.where(NotificationRead.read_at.is_(None))
        return (await self.session.execute(statement)).mappings().all()

    async def unread_count(self, user: UserResponse) -> int:
        statement = self._visible(user, func.count()).where(NotificationRead.read_at.is_(None))
        return (await self.session.execute(statement)).scalar_one()

    async def mark_read(self, user: UserResponse, ids: list[UUID]) -> None:
        visible = (
            select(Notification.id, literal(user.id))
            .where(Notification.id.in_(ids), self._visibility(user))
            .order_by(Notification.id)
            .with_for_update(read=True, key_share=True)
        )
        statement = (
            insert(NotificationRead)
            .from_select(["notification_id", "user_id"], visible)
            .on_conflict_do_nothing()
        )
        await self.session.execute(statement)
