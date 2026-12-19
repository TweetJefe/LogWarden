from enum import StrEnum


class AuditAction(StrEnum):
    USER_CREATED = "user.created"
    USER_RENAMED = "user.renamed"
    ROLE_CHANGED = "user.role_changed"
    USER_DISABLED = "user.disabled"
    USER_ENABLED = "user.enabled"
    PASSWORD_RESET = "user.password_reset"
    SESSION_REVOKED = "user.session_revoked"
    SESSIONS_REVOKED = "user.sessions_revoked"
