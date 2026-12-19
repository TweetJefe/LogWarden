from uuid import UUID

from sqlalchemy import and_, func, literal, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from logwarden.incidents.models import Incident
from logwarden.notifications.models import Notification, NotificationRead
from logwarden.notifications.schemas import NotificationFilters
from logwarden.users.schemas import UserResponse


class NotificationRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    @staticmethod
    def _visible(user: UserResponse, *columns):
        return (
            select(*columns)
            .select_from(Notification)
            .outerjoin(NotificationRead, and_(
                NotificationRead.notification_id == Notification.id,
                NotificationRead.user_id == user.id,
            ))
            .where(Notification.created_at >= user.created_at)
        )

    async def list_for(self, user: UserResponse, filters: NotificationFilters):
        statement = (
            self._visible(
                user, Notification.id, Notification.kind, Notification.incident_id,
                Notification.investigation_id, Notification.created_at, NotificationRead.read_at,
                Incident.service_name, Incident.error_code,
            )
            .join(Incident, Incident.id == Notification.incident_id)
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
            .where(Notification.id.in_(ids), Notification.created_at >= user.created_at)
            .order_by(Notification.id)
            .with_for_update(read=True, key_share=True)
        )
        statement = (
            insert(NotificationRead)
            .from_select(["notification_id", "user_id"], visible)
            .on_conflict_do_nothing()
        )
        await self.session.execute(statement)
