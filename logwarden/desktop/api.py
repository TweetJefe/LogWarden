from uuid import UUID

import httpx
from pydantic import TypeAdapter, ValidationError

from logwarden.evidence.schemas import EvidenceResponse
from logwarden.incidents.schemas import IncidentCreate, IncidentResponse
from logwarden.investigations.schemas import InvestigationCreate, InvestigationDetail, InvestigationResponse

API_PREFIX = "/api/v1"
PAGE_SIZE = 25


class ApiError(Exception):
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

    def request(self, method, path, schema, *, versioned=True, **kwargs):
        base_url = self.address + (API_PREFIX if versioned else "")
        try:
            with httpx.Client(base_url=base_url + "/", timeout=10, transport=self.transport) as client:
                response = client.request(method, path, **kwargs)
                response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            detail = exc.response.reason_phrase
            try:
                payload = exc.response.json()
                if isinstance(payload, dict) and isinstance(payload.get("detail"), str):
                    detail = payload["detail"][:400]
            except ValueError:
                pass
            raise ApiError(f"HTTP {exc.response.status_code} · {detail}") from exc
        except httpx.RequestError as exc:
            raise ApiError("Сервер недоступен. Проверьте адрес, соединение и работу API.") from exc
        try:
            return TypeAdapter(schema).validate_json(response.content)
        except ValidationError as exc:
            raise ApiError("Ответ сервера не соответствует формату LogWarden.") from exc

    def check(self):
        if self.request("GET", "health", dict, versioned=False).get("status") != "ok":
            raise ApiError("Сервер не подтвердил готовность.")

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
