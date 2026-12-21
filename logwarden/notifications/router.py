from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from logwarden.auth.authorization import AUTHORIZATION_RESPONSES, require_permission
from logwarden.auth.permissions import Permission
from logwarden.auth.router import AUTH_HEADERS
from logwarden.notifications.dependencies import NotificationServiceDependency
from logwarden.notifications.schemas import MarkRead, NotificationFilters, NotificationResponse, UnreadCount
from logwarden.users.schemas import UserResponse

router = APIRouter(prefix="/notifications", tags=["notifications"], responses=AUTHORIZATION_RESPONSES)
Recipient = Annotated[UserResponse, Depends(require_permission(Permission.NOTIFICATION_READ))]


@router.get("", response_model_exclude_unset=True)
async def list_notifications(
    user: Recipient, filters: Annotated[NotificationFilters, Query()],
    service: NotificationServiceDependency, response: Response,
) -> list[NotificationResponse]:
    response.headers.update(AUTH_HEADERS)
    return await service.list_for(user, filters)


@router.get("/unread-count")
async def unread_count(
    user: Recipient, service: NotificationServiceDependency, response: Response,
) -> UnreadCount:
    response.headers.update(AUTH_HEADERS)
    return await service.unread_count(user)


@router.put("/read", status_code=204)
async def mark_read(user: Recipient, data: MarkRead, service: NotificationServiceDependency) -> Response:
    await service.mark_read(user, data)
    return Response(status_code=204, headers=AUTH_HEADERS)
