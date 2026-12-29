import pytest

from logwarden.auth.exceptions import PermissionDeniedError
from logwarden.auth.permissions import Permission, ROLE_PERMISSIONS, check_permission
from logwarden.users.enums import UserRole

READERS = {UserRole.ADMIN, UserRole.ENGINEER, UserRole.VIEWER}
OPERATORS = {UserRole.ADMIN, UserRole.ENGINEER}
ADMINS = {UserRole.ADMIN}

EXPECTED_ROLES = {
    Permission.NOTIFICATION_READ: READERS,
    Permission.INCIDENT_READ: READERS,
    Permission.INCIDENT_CREATE: OPERATORS,
    Permission.INCIDENT_UPDATE: OPERATORS,
    Permission.INCIDENT_DELETE: ADMINS,
    Permission.INVESTIGATION_LIST: READERS,
    Permission.INVESTIGATION_READ: OPERATORS,
    Permission.INVESTIGATION_CREATE: OPERATORS,
    Permission.INVESTIGATION_UPDATE: OPERATORS,
    Permission.INVESTIGATION_START: OPERATORS,
    Permission.INVESTIGATION_DELETE: ADMINS,
    Permission.EVIDENCE_READ: OPERATORS,
    Permission.EVIDENCE_CAPTURE: OPERATORS,
    Permission.USER_READ: ADMINS,
    Permission.USER_CREATE: ADMINS,
    Permission.USER_UPDATE: ADMINS,
    Permission.USER_CHANGE_ROLE: ADMINS,
    Permission.USER_CHANGE_STATUS: ADMINS,
    Permission.USER_RESET_PASSWORD: ADMINS,
    Permission.USER_SESSION_READ: ADMINS,
    Permission.USER_SESSION_REVOKE: ADMINS,
    Permission.AI_USAGE_READ: ADMINS,
    Permission.AUDIT_READ: ADMINS,
    Permission.SERVICE_READ: OPERATORS,
    Permission.SERVICE_MANAGE: ADMINS,
    Permission.PROVIDER_MANAGE: ADMINS,
    Permission.GIT_CONNECTION_MANAGE: ADMINS,
    Permission.MODEL_PROFILE_READ: OPERATORS,
    Permission.MODEL_PROFILE_MANAGE: ADMINS,
}


def test_policy_covers_all_roles_and_permissions():
    assert set(ROLE_PERMISSIONS) == set(UserRole)
    assert set(EXPECTED_ROLES) == set(Permission)


@pytest.mark.parametrize("role", list(UserRole))
@pytest.mark.parametrize("permission", list(Permission))
def test_role_grants(role: UserRole, permission: Permission):
    if role in EXPECTED_ROLES[permission]:
        check_permission(role, permission)
    else:
        with pytest.raises(PermissionDeniedError):
            check_permission(role, permission)
