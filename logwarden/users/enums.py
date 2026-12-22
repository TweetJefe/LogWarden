from enum import StrEnum

class UserRole (StrEnum):
    ADMIN = "admin"
    ENGINEER = "engineer"
    VIEWER = "viewer"


class AdminBootstrapStatus(StrEnum):
    REQUIRED = "required"
    CREATED = "created"
    EXISTING = "existing"
    BLOCKED = "blocked"