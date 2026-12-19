from logwarden.notifications.repository import NotificationRepository
from logwarden.notifications.schemas import MarkRead, NotificationFilters, NotificationResponse, UnreadCount
from logwarden.users.schemas import UserResponse


class NotificationService:
    def __init__(self, repository: NotificationRepository):
        self.repository = repository

    async def list_for(self, user: UserResponse, filters: NotificationFilters) -> list[NotificationResponse]:
        async with self.repository.session.begin():
            rows = await self.repository.list_for(user, filters)
            return [NotificationResponse.model_validate(row) for row in rows]

    async def unread_count(self, user: UserResponse) -> UnreadCount:
        async with self.repository.session.begin():
            return UnreadCount(count=await self.repository.unread_count(user))

    async def mark_read(self, user: UserResponse, data: MarkRead) -> None:
        async with self.repository.session.begin():
            await self.repository.mark_read(user, data.ids)
