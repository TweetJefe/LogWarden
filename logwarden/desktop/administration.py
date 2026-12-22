from uuid import UUID

from logwarden.audit.schemas import AuditFilters
from logwarden.auth.permissions import Permission
from logwarden.auth.schemas import PasswordChange, SessionResponse
from logwarden.desktop.api import AccessDenied, DesktopApi, PAGE_SIZE
from logwarden.desktop.workspace import Page
from logwarden.detection.schemas import RuleCreate, RuleUpdate
from logwarden.investigations.usage import UsagePeriod
from logwarden.model_profiles.schemas import ProfileCreate, ProfileUpdate
from logwarden.notifications.schemas import MarkRead
from logwarden.providers.schemas import ProviderCreate, ProviderUpdate
from logwarden.services.schemas import ServiceCreate, ServiceFilters, ServiceUpdate
from logwarden.users.schemas import UserCreate, UserRoleUpdate, UserStatusUpdate, UserUpdate

ADMIN_ACTIONS = {
    "services": Permission.SERVICE_READ,
    "monitor": Permission.SERVICE_READ,
    "rules": Permission.SERVICE_READ,
    "groups": Permission.SERVICE_READ,
    "saveService": Permission.SERVICE_MANAGE,
    "deleteService": Permission.SERVICE_MANAGE,
    "saveRule": Permission.SERVICE_MANAGE,
    "deleteRule": Permission.SERVICE_MANAGE,
    "providers": Permission.PROVIDER_MANAGE,
    "saveProvider": Permission.PROVIDER_MANAGE,
    "deleteProvider": Permission.PROVIDER_MANAGE,
    "checkProvider": Permission.PROVIDER_MANAGE,
    "catalog": Permission.PROVIDER_MANAGE,
    "modelProfiles": Permission.MODEL_PROFILE_READ,
    "saveProfile": Permission.MODEL_PROFILE_MANAGE,
    "deleteProfile": Permission.MODEL_PROFILE_MANAGE,
    "usage": Permission.AI_USAGE_READ,
    "users": Permission.USER_READ,
    "createUser": Permission.USER_CREATE,
    "renameUser": Permission.USER_UPDATE,
    "setRole": Permission.USER_CHANGE_ROLE,
    "setActive": Permission.USER_CHANGE_STATUS,
    "resetPassword": Permission.USER_RESET_PASSWORD,
    "userSessions": Permission.USER_SESSION_READ,
    "revokeUser": Permission.USER_SESSION_REVOKE,
    "audit": Permission.AUDIT_READ,
    "notifications": Permission.NOTIFICATION_READ,
    "markRead": Permission.NOTIFICATION_READ,
    "sessions": None,
    "revoke": None,
    "password": None,
}


def page(items):
    return {"items": [item.model_dump(mode="json") for item in items[:PAGE_SIZE]], "more": len(items) > PAGE_SIZE}


def administration_request(api: DesktopApi, request: dict):
    action = request["action"]
    permission = ADMIN_ACTIONS[action]
    if permission is not None and not api.allows(permission):
        raise AccessDenied()
    offset = Page.model_validate(request).offset
    data = request.get("data")
    key = UUID(request["id"]) if "id" in request else None
    if key is None and action in {
        "monitor", "rules", "groups", "deleteService", "deleteProvider", "checkProvider", "catalog",
        "deleteProfile", "renameUser", "setRole", "setActive", "resetPassword", "userSessions", "revokeUser",
    }:
        raise ValueError("Missing id")
    if key == api.profile.id and action in {"setRole", "setActive", "resetPassword", "renameUser", "revokeUser"}:
        raise AccessDenied()
    match action:
        case "services":
            return page(api.services(ServiceFilters(offset=offset, limit=PAGE_SIZE + 1)))
        case "monitor":
            result = api.monitoring_status(key)
        case "rules":
            return page(api.rules(key, offset))
        case "groups":
            return page(api.detection_groups(key, offset))
        case "saveService":
            result = (api.update_service(key, ServiceUpdate.model_validate(data)) if key
                      else api.create_service(ServiceCreate.model_validate(data)))
        case "deleteService":
            return api.delete_service(key)
        case "saveRule":
            service = UUID(request["serviceId"])
            result = (api.update_rule(service, key, RuleUpdate.model_validate(data)) if key
                      else api.create_rule(service, RuleCreate.model_validate(data)))
        case "deleteRule":
            return api.delete_rule(UUID(request["serviceId"]), UUID(request["id"]))
        case "providers":
            return [item.model_dump(mode="json") for item in api.providers()]
        case "saveProvider":
            result = (api.update_provider(key, ProviderUpdate.model_validate(data)) if key
                      else api.create_provider(ProviderCreate.model_validate(data)))
        case "deleteProvider":
            return api.delete_provider(key)
        case "checkProvider":
            result = api.test_provider(key)
        case "catalog":
            result = api.provider_models(key)
        case "modelProfiles":
            return [item.model_dump(mode="json") for item in api.model_profiles()]
        case "saveProfile":
            result = (api.update_model_profile(key, ProfileUpdate.model_validate(data)) if key
                      else api.create_model_profile(ProfileCreate.model_validate(data)))
        case "deleteProfile":
            return api.delete_model_profile(key)
        case "usage":
            result = api.ai_usage(UsagePeriod(request["period"]), provider="all")
        case "users":
            return page(api.users(offset, search=request.get("search", "")))
        case "createUser":
            result = api.create_user(UserCreate.model_validate(data))
        case "renameUser":
            result = api.rename_user(key, UserUpdate.model_validate(data))
        case "setRole":
            result = api.change_role(key, UserRoleUpdate.model_validate(data).role)
        case "setActive":
            result = api.change_status(key, UserStatusUpdate.model_validate(data).is_active)
        case "password" | "resetPassword":
            return api.change_password(PasswordChange.model_validate(data), key if action == "resetPassword" else None)
        case "userSessions" | "sessions":
            return page(api.sessions(offset, key if action == "userSessions" else None))
        case "revoke" | "revokeUser":
            user = key if action == "revokeUser" else None
            if request.get("all") is True:
                return api.revoke_all_sessions(user)
            session = SessionResponse.model_validate(request["session"])
            return api.revoke_session(session, user)
        case "audit":
            return page(api.audit_events(AuditFilters(offset=offset, limit=PAGE_SIZE + 1)))
        case "notifications":
            return page(api.notifications(offset, unread_only=request.get("unread") is True))
        case "markRead":
            return api.mark_read(MarkRead.model_validate(data).ids)
        case _:
            raise ValueError("Unknown operation")
    return result.model_dump(mode="json")
