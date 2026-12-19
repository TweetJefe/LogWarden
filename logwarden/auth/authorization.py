from collections.abc import Awaitable, Callable

from logwarden.auth.audit import audit
from logwarden.auth.current_user import CurrentUserDependency
from logwarden.auth.exceptions import PermissionDeniedError
from logwarden.auth.permissions import Permission, check_permission
from logwarden.users.schemas import UserResponse


AUTHORIZATION_RESPONSES = {
    401: {"description": "Missing or invalid access token"},
    403: {"description": "Insufficient permissions"},
}


def require_permission(permission: Permission) -> Callable[[UserResponse], Awaitable[UserResponse]]:
    async def authorize(current_user: CurrentUserDependency) -> UserResponse:
        try:
            check_permission(current_user.role, permission)
        except PermissionDeniedError:
            audit("auth.permission.denied", user_id=current_user.id, permission=permission, warning=True)
            raise
        return current_user

    return authorize
