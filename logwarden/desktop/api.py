from collections.abc import Callable
from ipaddress import ip_address
from threading import Lock
from uuid import UUID

import httpx
from pydantic import TypeAdapter, ValidationError

from logwarden.audit.schemas import AuditEventResponse, AuditFilters
from logwarden.auth.permissions import ROLE_PERMISSIONS, Permission
from logwarden.auth.schemas import PasswordChange, SessionResponse, TokenResponse
from logwarden.detection.schemas import DetectionGroupResponse, DetectionResponse, RuleCreate, RuleResponse, RuleUpdate
from logwarden.evidence.schemas import EvidenceResponse
from logwarden.incidents.schemas import IncidentCreate, IncidentResponse
from logwarden.investigations.schemas import InvestigationCreate, InvestigationDetail, InvestigationResponse, InvestigationUpdate
from logwarden.investigations.usage import UsagePeriod, UsageProvider, UsageSummary
from logwarden.model_profiles.schemas import ProfileCreate, ProfileResponse, ProfileUpdate
from logwarden.notifications.schemas import MarkRead, NotificationResponse, UnreadCount
from logwarden.providers.privacy import BLOCKED_MESSAGE
from logwarden.providers.schemas import (
    ProviderCheckResponse, ProviderCreate, ProviderModelsResponse, ProviderResponse, ProviderUpdate,
)
from logwarden.services.schemas import MonitoringStatus, ServiceCreate, ServiceFilters, ServiceResponse, ServiceUpdate
from logwarden.users.enums import UserRole
from logwarden.users.schemas import UserCreate, UserResponse, UserUpdate

API_PREFIX = "/api/v1"
PAGE_SIZE = 25


class ApiError(Exception):
    pass


class ResponseError(ApiError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class InvalidLogin(ApiError):
    pass


class RateLimited(ApiError):
    pass


class SessionExpired(ApiError):
    pass


class AccessDenied(ApiError):
    pass


class DesktopApi:
    def __init__(
        self, address: str, *, transport: httpx.BaseTransport | None = None,
        connected: Callable[[], bool] | None = None,
    ):
        self._connected = connected
        try:
            url = httpx.URL(address.strip())
        except httpx.InvalidURL as exc:
            raise ApiError("Invalid server address.") from exc
        if url.scheme not in {"https", "http"} or not url.host or url.userinfo or url.query or url.fragment:
            raise ApiError("Enter an API URL such as http://localhost:8000 or https://server/logwarden.")
        self.address = str(url).rstrip("/").removesuffix(API_PREFIX)
        self.transport = transport
        self._trust_env = url.host != "127.0.0.1"

        self._lock = Lock()
        self._tokens: TokenResponse | None = None
        self.profile: UserResponse | None = None

    def _send(self, method, path, *, public_root=False, **kwargs):
        base_url = self.address if public_root else self.address + API_PREFIX
        try:
            with httpx.Client(
                base_url=base_url + "/", timeout=10, transport=self.transport, trust_env=self._trust_env,
            ) as client:
                if self._connected is not None and not self._connected():
                    raise SessionExpired("SSH connection closed. Reconnect to the server.")
                return client.request(method, path, **kwargs)
        except httpx.RequestError as exc:
            raise ApiError("Server unavailable. Check the address, network connection, and API status.") from exc

    @staticmethod
    def _parse(response, schema, *, sensitive=False):
        if response.status_code == 403:
            raise AccessDenied("You do not have permission to perform this action.")
        if response.status_code == 429:
            wait = response.headers.get("Retry-After", "")
            if wait.isdecimal() and len(wait) <= 5:
                raise RateLimited(f"Too many attempts. Try again in {wait} s.")
            raise RateLimited("Too many attempts. Try again later.")
        if not response.is_success:
            detail = response.reason_phrase
            try:
                payload = response.json()
                if isinstance(payload, dict) and isinstance(payload.get("detail"), str):
                    detail = payload["detail"][:400]
            except ValueError:
                pass
            messages = {
                BLOCKED_MESSAGE: "Only local models are allowed. Check the connection and fallback profiles.",
                "Provider connection not found": "Connection not found. Refresh the list.",
                "Provider name already exists": "A connection with this name already exists.",
                "Provider connection is used by a model profile": "Move or delete the profiles using this connection first.",
                "Invalid provider request": "Check the URL, API key, response format, and limits.",
                "Provider key storage unavailable": "Check PROVIDER_ENCRYPTION_KEY on the server.",
                "Clear the stored API key before changing the provider or endpoint":
                    "Replace or remove the saved key when changing the URL or provider.",
                "Model profile not found": "Model profile not found. Refresh the list.",
                "Model profile name already exists": "A profile with this name already exists.",
                "Model profile or provider is disabled": "The model profile or connection is disabled.",
                "Model profile or provider is no longer available": "Check the profiles and connections before starting.",
                "Choose a local Ollama model": "Select a local Ollama model.",
                "A primary profile cannot also be a fallback": "The primary profile cannot also be a fallback.",
                "Service not found": "Service not found. Refresh the list.",
                "Service already exists in this environment": "A service with this name already exists in this environment.",
                "Service has related incidents and cannot be deleted": "This service has incidents and cannot be deleted.",
                "Cannot change the name or environment of a service with incidents":
                    "This service has incidents. Its name and environment cannot be changed.",
                "Invalid log path under LOG_SOURCE_ROOT": "Check the file path in the server's log directory.",
                "Detection rule not found": "Rule not found. Refresh the list.",
                "Rule name already exists for this service": "A rule with this name already exists for this service.",
                "Provide level or status_code": "Specify a log level or HTTP status code.",
                "Username is already in use": "This username is already taken.",
                "At least one active administrator is required": "At least one administrator must remain active.",
                "User not found": "User not found.",
                "Active session not found": "This session has already ended. Refresh the list.",
                "Invalid password change request": "Check the current and new passwords.",
                "Invalid user request": "Check the user details.",
            }
            fallback = f"HTTP {response.status_code}" if sensitive else f"HTTP {response.status_code} · {detail}"
            raise ResponseError(response.status_code, messages.get(detail, fallback))
        if schema is None:
            return None
        try:
            return TypeAdapter(schema).validate_json(response.content)
        except ValidationError:
            raise ApiError("The server returned an unexpected response format.") from None

    def check(self):
        if self._parse(self._send("GET", "health", public_root=True), dict).get("status") != "ok":
            raise ApiError("The server is not ready.")

    def check_ready(self):
        self.check()
        if self._parse(self._send("GET", "ready", public_root=True), dict).get("status") != "ready":
            raise ApiError("Database is not ready.")

    def login(self, username: str, password: str):
        url = httpx.URL(self.address)
        if url.scheme != "https" and url.host != "localhost":
            try:
                local = ip_address(url.host).is_loopback
            except ValueError:
                local = False
            if not local:
                raise ApiError("Use HTTPS to sign in to a remote server.")
        with self._lock:
            self._clear()
            response = self._send("POST", "auth/login", json={"username": username, "password": password})
            if response.status_code == 401:
                raise InvalidLogin("Invalid username or password.")
            if response.status_code == 422:
                raise ApiError("Check the username and password format.")
            self._tokens = self._parse(response, TokenResponse)
            try:
                self.profile = self._authorized("GET", "auth/me", UserResponse)
            except ApiError:
                self._clear()
                raise
            return self.profile

    def refresh_profile(self) -> UserResponse:
        with self._lock:
            self.profile = self._authorized("GET", "auth/me", UserResponse)
            return self.profile

    def allows(self, permission: Permission) -> bool:
        return self.profile is not None and permission in ROLE_PERMISSIONS[self.profile.role]

    def _clear(self):
        self._tokens = None
        self.profile = None

    def _authorized(self, method, path, schema, **kwargs):
        if self._tokens is None:
            raise SessionExpired("Sign in to LogWarden.")
        for attempt in range(2):
            headers = {"Authorization": f"Bearer {self._tokens.access_token}"}
            if path.split("/", 1)[0] == "model-profiles":
                headers["X-LogWarden-Profile-Timeout"] = "true"
            if schema is InvestigationDetail:
                headers["X-LogWarden-Generation-Diagnostics"] = "true"
            response = self._send(method, path, headers=headers, **kwargs)
            if response.status_code != 401:
                sensitive = "api_key" in (kwargs.get("json") or {})
                return self._parse(response, schema, sensitive=sensitive)
            if method == "PATCH" and path.endswith("/password"):
                try:
                    detail = response.json()
                except ValueError:
                    detail = None
                if isinstance(detail, dict) and detail.get("detail") == "Invalid username or password":
                    raise InvalidLogin("Incorrect current password.")
            if attempt:
                break
            refresh = self._tokens.refresh_token
            try:
                result = self._send("POST", "auth/refresh", json={"refresh_token": refresh})
                self._tokens = self._parse(result, TokenResponse)
            except ApiError:
                break
        self._clear()
        raise SessionExpired("Could not refresh the session. Sign in again.")

    def request(self, method, path, schema, **kwargs):
        with self._lock:
            return self._authorized(method, path, schema, **kwargs)

    def logout(self):
        with self._lock:
            try:
                if self._tokens is not None:
                    self._authorized("POST", "auth/logout", None)
            finally:
                self._clear()

    def notifications(self, offset: int, unread_only: bool = False) -> list[NotificationResponse]:
        params = {"offset": offset, "limit": PAGE_SIZE + 1, "unread_only": unread_only}
        return self.request("GET", "notifications", list[NotificationResponse], params=params)

    def unread_count(self) -> int:
        return self.request("GET", "notifications/unread-count", UnreadCount).count

    def mark_read(self, ids: list[UUID]) -> None:
        body = MarkRead(ids=ids).model_dump(mode="json")
        self.request("PUT", "notifications/read", None, json=body)

    def incident(self, incident_id: UUID) -> IncidentResponse:
        return self.request("GET", f"incidents/{incident_id}", IncidentResponse)

    def incidents(self, offset: int):
        return self.request("GET", "incidents", list[IncidentResponse],
                            params={"offset": offset, "limit": PAGE_SIZE + 1})

    def create_incident(self, data: IncidentCreate):
        return self.request("POST", "incidents", IncidentResponse, json=data.model_dump(mode="json"))

    def runs(self, incident_id: UUID, offset: int):
        return self.request("GET", "investigations", list[InvestigationResponse],
                            params={"incident_id": str(incident_id), "offset": offset, "limit": PAGE_SIZE + 1})

    def create_run(self, data: InvestigationCreate):
        return self.request("POST", "investigations", InvestigationResponse, json=data.model_dump(mode="json", exclude_defaults=True))

    def update_run(self, run_id: UUID, data: InvestigationUpdate) -> InvestigationResponse:
        return self.request("PATCH", f"investigations/{run_id}", InvestigationResponse,
                            json=data.model_dump(mode="json", exclude_unset=True))

    def start(self, run_id: UUID):
        return self.request("POST", f"investigations/{run_id}/start", InvestigationResponse)

    def detail(self, run_id: UUID):
        return self.request("GET", f"investigations/{run_id}", InvestigationDetail)

    def evidence(self, run_id: UUID):
        return self.request("GET", f"investigations/{run_id}/evidence", EvidenceResponse)

    def users(self, offset: int, search: str = "", role: UserRole | None = None, is_active: bool | None = None):
        params = {"offset": offset, "limit": PAGE_SIZE + 1}
        if search:
            params["search"] = search
        if role is not None:
            params["role"] = role.value
        if is_active is not None:
            params["is_active"] = is_active
        return self.request("GET", "users", list[UserResponse], params=params)

    def user(self, user_id: UUID) -> UserResponse:
        return self.request("GET", f"users/{user_id}", UserResponse)

    def create_user(self, data: UserCreate) -> UserResponse:
        body = {"username": data.username, "password": data.password.get_secret_value()}
        return self.request("POST", "users", UserResponse, json=body)

    def _update_user(self, user_id: UUID, suffix: str, data: dict) -> UserResponse:
        with self._lock:
            user = self._authorized("PATCH", f"users/{user_id}{suffix}", UserResponse, json=data)
            if self.profile.id == user.id:
                if user.is_active:
                    self.profile = user
                else:
                    self._clear()
            return user

    def rename_user(self, user_id: UUID, data: UserUpdate) -> UserResponse:
        return self._update_user(user_id, "", data.model_dump())

    def change_role(self, user_id: UUID, role: UserRole) -> UserResponse:
        return self._update_user(user_id, "/role", {"role": role.value})

    def change_status(self, user_id: UUID, is_active: bool) -> UserResponse:
        return self._update_user(user_id, "/status", {"is_active": is_active})

    def change_password(self, data: PasswordChange, user_id: UUID | None = None) -> None:
        path = "auth/me/password" if user_id is None else f"users/{user_id}/password"
        body = {
            "current_password": data.current_password.get_secret_value(),
            "new_password": data.new_password.get_secret_value(),
        }
        with self._lock:
            self._authorized("PATCH", path, None, json=body)
            if user_id is None:
                self._clear()

    @staticmethod
    def _session_path(user_id: UUID | None) -> str:
        return "auth/me/sessions" if user_id is None else f"users/{user_id}/sessions"

    def sessions(self, offset: int, user_id: UUID | None = None) -> list[SessionResponse]:
        return self.request(
            "GET", self._session_path(user_id), list[SessionResponse],
            params={"offset": offset, "limit": PAGE_SIZE + 1},
        )

    def revoke_session(self, session: SessionResponse, user_id: UUID | None = None) -> None:
        with self._lock:
            self._authorized("DELETE", f"{self._session_path(user_id)}/{session.id}", None)
            if session.is_current:
                self._clear()

    def revoke_all_sessions(self, user_id: UUID | None = None) -> None:
        with self._lock:
            self._authorized("DELETE", self._session_path(user_id), None)
            if user_id is None or user_id == self.profile.id:
                self._clear()

    def _all_pages(self, path, schema):
        items = []
        seen = set()
        while True:
            page = self.request("GET", path, list[schema], params={"offset": len(items), "limit": 100})
            if any(row.id in seen for row in page):
                raise ApiError("The list has changed. Refresh it again.")
            items.extend(page)
            if len(page) < 100:
                return items
            seen.update(row.id for row in page)

    def providers(self) -> list[ProviderResponse]:
        return self._all_pages("providers", ProviderResponse)

    @staticmethod
    def _provider_body(data: ProviderCreate | ProviderUpdate) -> dict:
        body = data.model_dump(mode="json", exclude_unset=True)
        if "api_key" in data.model_fields_set:
            body["api_key"] = data.api_key.get_secret_value() if data.api_key is not None else None
        return body

    def create_provider(self, data: ProviderCreate) -> ProviderResponse:
        return self.request("POST", "providers", ProviderResponse, json=self._provider_body(data))

    def update_provider(self, provider_id: UUID, data: ProviderUpdate) -> ProviderResponse:
        return self.request("PATCH", f"providers/{provider_id}", ProviderResponse, json=self._provider_body(data))

    def delete_provider(self, provider_id: UUID) -> None:
        self.request("DELETE", f"providers/{provider_id}", None)

    def test_provider(self, provider_id: UUID) -> ProviderCheckResponse:
        return self.request("POST", f"providers/{provider_id}/test", ProviderCheckResponse)

    def provider_models(self, provider_id: UUID) -> ProviderModelsResponse:
        return self.request("GET", f"providers/{provider_id}/models", ProviderModelsResponse)

    def model_profiles(self) -> list[ProfileResponse]:
        return self._all_pages("model-profiles", ProfileResponse)

    def create_model_profile(self, data: ProfileCreate) -> ProfileResponse:
        payload = data.model_dump(mode="json", exclude_unset=True)
        return self.request("POST", "model-profiles", ProfileResponse, json=payload)

    def update_model_profile(self, profile_id: UUID, data: ProfileUpdate) -> ProfileResponse:
        return self.request("PATCH", f"model-profiles/{profile_id}", ProfileResponse,
                            json=data.model_dump(mode="json", exclude_unset=True))

    def delete_model_profile(self, profile_id: UUID) -> None:
        self.request("DELETE", f"model-profiles/{profile_id}", None)

    def ai_usage(
        self, period: UsagePeriod = UsagePeriod.MONTH, provider: UsageProvider | None = None, provider_id: UUID | None = None,
    ) -> UsageSummary:
        params = {"period": period.value}
        if provider:
            params["provider"] = provider
        if provider_id:
            params["provider_id"] = str(provider_id)
        return self.request("GET", "investigations/usage", UsageSummary, params=params)

    def audit_events(self, filters: AuditFilters) -> list[AuditEventResponse]:
        params = filters.model_dump(mode="json", exclude_none=True)
        return self.request("GET", "audit-logs", list[AuditEventResponse], params=params)

    def services(self, filters: ServiceFilters) -> list[ServiceResponse]:
        params = filters.model_dump(mode="json", exclude_none=True)
        return self.request("GET", "services", list[ServiceResponse], params=params)

    def service_options(self) -> list[ServiceResponse]:
        return self._all_pages("services", ServiceResponse)

    def service(self, service_id: UUID) -> ServiceResponse:
        return self.request("GET", f"services/{service_id}", ServiceResponse)

    def create_service(self, data: ServiceCreate) -> ServiceResponse:
        return self.request("POST", "services", ServiceResponse, json=data.model_dump(mode="json"))

    def update_service(self, service_id: UUID, data: ServiceUpdate) -> ServiceResponse:
        changes = data.model_dump(mode="json", exclude_unset=True)
        return self.request("PATCH", f"services/{service_id}", ServiceResponse, json=changes)

    def delete_service(self, service_id: UUID) -> None:
        self.request("DELETE", f"services/{service_id}", None)

    def monitoring_status(self, service_id: UUID) -> MonitoringStatus:
        return self.request("GET", f"services/{service_id}/monitoring", MonitoringStatus)

    def rules(self, service_id: UUID, offset: int) -> list[RuleResponse]:
        return self.request("GET", f"services/{service_id}/detection-rules", list[RuleResponse],
                            params={"offset": offset, "limit": PAGE_SIZE + 1})

    def rule(self, service_id: UUID, rule_id: UUID) -> RuleResponse:
        return self.request("GET", f"services/{service_id}/detection-rules/{rule_id}", RuleResponse)

    def create_rule(self, service_id: UUID, data: RuleCreate) -> RuleResponse:
        return self.request("POST", f"services/{service_id}/detection-rules", RuleResponse,
                            json=data.model_dump(mode="json"))

    def update_rule(self, service_id: UUID, rule_id: UUID, data: RuleUpdate) -> RuleResponse:
        return self.request("PATCH", f"services/{service_id}/detection-rules/{rule_id}", RuleResponse,
                            json=data.model_dump(mode="json", exclude_unset=True))

    def delete_rule(self, service_id: UUID, rule_id: UUID) -> None:
        self.request("DELETE", f"services/{service_id}/detection-rules/{rule_id}", None)

    def detection_groups(self, service_id: UUID, offset: int, rule_id: UUID | None = None) -> list[DetectionGroupResponse]:
        params = {"offset": offset, "limit": PAGE_SIZE + 1}
        if rule_id is not None:
            params["rule_id"] = str(rule_id)
        return self.request("GET", f"services/{service_id}/detection-groups", list[DetectionGroupResponse], params=params)

    def detections(self, service_id: UUID, group_id: UUID, offset: int) -> list[DetectionResponse]:
        params = {"offset": offset, "limit": PAGE_SIZE + 1, "group_id": str(group_id)}
        return self.request("GET", f"services/{service_id}/detections", list[DetectionResponse], params=params)
