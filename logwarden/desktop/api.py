from ipaddress import ip_address
from threading import Lock
from uuid import UUID

import httpx
from pydantic import TypeAdapter, ValidationError

from logwarden.auth.permissions import ROLE_PERMISSIONS, Permission
from logwarden.auth.schemas import TokenResponse
from logwarden.evidence.schemas import EvidenceResponse
from logwarden.incidents.schemas import IncidentCreate, IncidentResponse
from logwarden.investigations.schemas import InvestigationCreate, InvestigationDetail, InvestigationResponse
from logwarden.users.schemas import UserResponse

API_PREFIX = "/api/v1"
PAGE_SIZE = 25


class ApiError(Exception):
    pass


class SessionExpired(ApiError):
    pass


class DesktopApi:
    def __init__(self, address: str, *, transport: httpx.BaseTransport | None = None):
        try:
            url = httpx.URL(address.strip())
        except httpx.InvalidURL as exc:
            raise ApiError("Некорректный адрес сервера.") from exc
        if url.scheme not in {"https", "http"} or not url.host or url.userinfo or url.query or url.fragment:
            raise ApiError("Введите адрес API в формате http://localhost:8000 или https://server/logwarden.")
        self.address = str(url).rstrip("/").removesuffix(API_PREFIX)
        self.transport = transport

        self._lock = Lock()
        self._tokens: TokenResponse | None = None
        self.profile: UserResponse | None = None

    def _send(self, method, path, *, public_root=False, **kwargs):
        base_url = self.address if public_root else self.address + API_PREFIX
        try:
            with httpx.Client(base_url=base_url + "/", timeout=10, transport=self.transport) as client:
                return client.request(method, path, **kwargs)
        except httpx.RequestError as exc:
            raise ApiError("Сервер недоступен. Проверьте адрес, соединение и работу API.") from exc

    @staticmethod
    def _parse(response, schema):
        if response.status_code == 403:
            raise ApiError("Недостаточно прав для этого действия.")
        if not response.is_success:
            detail = response.reason_phrase
            try:
                payload = response.json()
                if isinstance(payload, dict) and isinstance(payload.get("detail"), str):
                    detail = payload["detail"][:400]
            except ValueError:
                pass
            raise ApiError(f"HTTP {response.status_code} · {detail}")
        if schema is None:
            return None
        try:
            return TypeAdapter(schema).validate_json(response.content)
        except ValidationError:
            raise ApiError("Ответ сервера не соответствует формату LogWarden.") from None

    def check(self):
        if self._parse(self._send("GET", "health", public_root=True), dict).get("status") != "ok":
            raise ApiError("Сервер не подтвердил готовность.")

    def login(self, username: str, password: str):
        url = httpx.URL(self.address)
        if url.scheme != "https" and url.host != "localhost":
            try:
                local = ip_address(url.host).is_loopback
            except ValueError:
                local = False
            if not local:
                raise ApiError("Для входа на удалённый сервер используйте HTTPS.")
        with self._lock:
            self._clear()
            response = self._send("POST", "auth/login", json={"username": username, "password": password})
            if response.status_code == 401:
                raise ApiError("Неверное имя пользователя или пароль.")
            if response.status_code == 429:
                wait = response.headers.get("Retry-After", "")
                if wait.isdecimal() and len(wait) <= 5:
                    raise ApiError(f"Слишком много попыток входа. Повторите через {wait} с.")
                raise ApiError("Слишком много попыток входа. Попробуйте позже.")
            if response.status_code == 422:
                raise ApiError("Проверьте формат имени пользователя и пароля.")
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
            raise SessionExpired("Войдите в LogWarden.")
        for attempt in range(2):
            headers = {"Authorization": f"Bearer {self._tokens.access_token}"}
            response = self._send(method, path, headers=headers, **kwargs)
            if response.status_code != 401:
                return self._parse(response, schema)
            if attempt:
                break
            refresh = self._tokens.refresh_token
            try:
                result = self._send("POST", "auth/refresh", json={"refresh_token": refresh})
                self._tokens = self._parse(result, TokenResponse)
            except ApiError:
                break
        self._clear()
        raise SessionExpired("Не удалось обновить сессию. Войдите снова.")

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

    def incidents(self, offset: int):
        return self.request("GET", "incidents", list[IncidentResponse],
                            params={"offset": offset, "limit": PAGE_SIZE + 1})

    def create_incident(self, data: IncidentCreate):
        return self.request("POST", "incidents", IncidentResponse, json=data.model_dump(mode="json"))

    def runs(self, incident_id: UUID, offset: int):
        return self.request("GET", "investigations", list[InvestigationResponse],
                            params={"incident_id": str(incident_id), "offset": offset, "limit": PAGE_SIZE + 1})

    def create_run(self, data: InvestigationCreate):
        return self.request("POST", "investigations", InvestigationResponse, json=data.model_dump(mode="json"))

    def start(self, run_id: UUID):
        return self.request("POST", f"investigations/{run_id}/start", InvestigationResponse)

    def detail(self, run_id: UUID):
        return self.request("GET", f"investigations/{run_id}", InvestigationDetail)

    def evidence(self, run_id: UUID):
        return self.request("GET", f"investigations/{run_id}/evidence", EvidenceResponse)
