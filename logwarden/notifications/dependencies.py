from typing import Annotated

from fastapi import Depends

from logwarden.db.dependencies import SessionDependency
from logwarden.notifications.repository import NotificationRepository
from logwarden.notifications.service import NotificationService


def get_notification_service(session: SessionDependency) -> NotificationService:
    return NotificationService(NotificationRepository(session))


NotificationServiceDependency = Annotated[NotificationService, Depends(get_notification_service)]
