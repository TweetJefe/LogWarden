from enum import StrEnum
from types import MappingProxyType

from logwarden.auth.exceptions import PermissionDeniedError
from logwarden.users.enums import UserRole


class Permission(StrEnum):
    NOTIFICATION_READ = "notification:read"
    INCIDENT_READ = "incident:read"
    INCIDENT_CREATE = "incident:create"
    INCIDENT_UPDATE = "incident:update"
    INCIDENT_DELETE = "incident:delete"
    INVESTIGATION_LIST = "investigation:list"
    INVESTIGATION_READ = "investigation:read"
    INVESTIGATION_CREATE = "investigation:create"
    INVESTIGATION_UPDATE = "investigation:update"
    INVESTIGATION_START = "investigation:start"
    INVESTIGATION_DELETE = "investigation:delete"
    EVIDENCE_READ = "evidence:read"
    EVIDENCE_CAPTURE = "evidence:capture"
    USER_READ = "user:read"
    USER_CREATE = "user:create"
    USER_UPDATE = "user:update"
    USER_CHANGE_ROLE = "user:change_role"
    USER_CHANGE_STATUS = "user:change_status"
    USER_RESET_PASSWORD = "user:reset_password"
    USER_SESSION_READ = "user:session_read"
    USER_SESSION_REVOKE = "user:session_revoke"
    AI_USAGE_READ = "ai_usage:read"
    AUDIT_READ = "audit:read"
    SERVICE_READ = "service:read"
    SERVICE_MANAGE = "service:manage"
    PROVIDER_MANAGE = "provider:manage"
    GIT_CONNECTION_MANAGE = "git_connection:manage"
    MODEL_PROFILE_READ = "model_profile:read"
    MODEL_PROFILE_MANAGE = "model_profile:manage"


_VIEWER = frozenset({
    Permission.NOTIFICATION_READ,
    Permission.INCIDENT_READ,
    Permission.INVESTIGATION_LIST,
})

_ENGINEER = _VIEWER | {
    Permission.INCIDENT_CREATE,
    Permission.INCIDENT_UPDATE,
    Permission.INVESTIGATION_READ,
    Permission.INVESTIGATION_CREATE,
    Permission.INVESTIGATION_UPDATE,
    Permission.INVESTIGATION_START,
    Permission.EVIDENCE_READ,
    Permission.EVIDENCE_CAPTURE,
    Permission.SERVICE_READ,
    Permission.MODEL_PROFILE_READ,
}

_ADMIN = _ENGINEER | {
    Permission.INCIDENT_DELETE,
    Permission.INVESTIGATION_DELETE,
    Permission.USER_READ,
    Permission.USER_CREATE,
    Permission.USER_UPDATE,
    Permission.USER_CHANGE_ROLE,
    Permission.USER_CHANGE_STATUS,
    Permission.USER_RESET_PASSWORD,
    Permission.USER_SESSION_READ,
    Permission.USER_SESSION_REVOKE,
    Permission.AI_USAGE_READ,
    Permission.AUDIT_READ,
    Permission.SERVICE_MANAGE,
    Permission.PROVIDER_MANAGE,
    Permission.GIT_CONNECTION_MANAGE,
    Permission.MODEL_PROFILE_MANAGE,
}

ROLE_PERMISSIONS = MappingProxyType({
    UserRole.VIEWER: _VIEWER,
    UserRole.ENGINEER: _ENGINEER,
    UserRole.ADMIN: _ADMIN,
})


def check_permission(role: UserRole, permission: Permission) -> None:
    if permission not in ROLE_PERMISSIONS.get(role, frozenset()):
        raise PermissionDeniedError()
