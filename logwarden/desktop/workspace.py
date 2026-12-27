from uuid import UUID

from pydantic import BaseModel, Field

from logwarden.auth.permissions import Permission
from logwarden.desktop.api import AccessDenied, DesktopApi
from logwarden.incidents.enums import IncidentStatus
from logwarden.incidents.schemas import IncidentCreate, IncidentResponse, IncidentStatusUpdate
from logwarden.investigations.schemas import InvestigationCreate, InvestigationResponse
from logwarden.reports.export import ReportFormat, render_report


class Page(BaseModel):
    offset: int = Field(default=0, ge=0, le=2**63 - 1)
    limit: int = Field(default=50, ge=1, le=99)


PERMISSIONS = {
    "incidents": Permission.INCIDENT_READ,
    "incident": Permission.INCIDENT_READ,
    "createIncident": Permission.INCIDENT_CREATE,
    "changeStatus": Permission.INCIDENT_UPDATE,
    "runs": Permission.INVESTIGATION_LIST,
    "run": Permission.INVESTIGATION_READ,
    "createRun": Permission.INVESTIGATION_CREATE,
    "startRun": Permission.INVESTIGATION_START,
    "snapshot": Permission.EVIDENCE_READ,
    "serviceOptions": Permission.SERVICE_READ,
    "profiles": Permission.MODEL_PROFILE_READ,
    "exportReport": Permission.INVESTIGATION_READ,
}


def records(api: DesktopApi, request: dict):
    page = Page.model_validate(request)
    params = {"offset": page.offset, "limit": page.limit + 1}
    if request["action"] == "incidents":
        if request.get("status"):
            params["status"] = IncidentStatus(request["status"]).value
        rows = api.request("GET", "incidents", list[IncidentResponse], params=params)
    else:
        if request.get("incidentId"):
            params["incident_id"] = str(UUID(request["incidentId"]))
        rows = api.request("GET", "investigations", list[InvestigationResponse], params=params)
    return {
        "items": [row.model_dump(mode="json") for row in rows[:page.limit]],
        "more": len(rows) > page.limit,
    }


def workspace_request(api: DesktopApi, request: dict):
    action = request["action"]
    if not api.allows(PERMISSIONS[action]):
        raise AccessDenied()
    if action in {"incidents", "runs"}:
        return records(api, request)
    if action == "serviceOptions":
        return [
            service.model_dump(mode="json", include={"id", "name", "environment"})
            for service in api.service_options()
        ]
    if action == "profiles":
        return [
            profile.model_dump(mode="json", include={"id", "name", "model_name", "provider_type", "free_fallback_models"})
            for profile in api.model_profiles() if profile.is_enabled and profile.provider_enabled
        ]
    if action == "createIncident":
        return api.create_incident(IncidentCreate.model_validate(request["data"])).model_dump(mode="json")
    if action == "createRun":
        return api.create_run(InvestigationCreate.model_validate(request["data"])).model_dump(mode="json")
    key = UUID(request["id"])
    if action == "incident":
        return api.incident(key).model_dump(mode="json")
    if action == "changeStatus":
        change = IncidentStatusUpdate(status=request["status"])
        return api.request(
            "PATCH", f"incidents/{key}/status", IncidentResponse, json=change.model_dump(mode="json"),
        ).model_dump(mode="json")
    if action == "startRun":
        return api.start(key).model_dump(mode="json")
    if action == "snapshot":
        snapshot = api.evidence(key)
        if snapshot.investigation_id != key:
            raise ValueError("Mismatched snapshot")
        return snapshot.model_dump(mode="json")
    detail = api.detail(key)
    if detail.id != key:
        raise ValueError("Mismatched investigation")
    report = detail.exportable_report
    if action == "exportReport":
        if report is None:
            raise ValueError("No matching report")
        return render_report(report, ReportFormat(request["format"])).decode("utf-8")
    data = detail.model_dump(mode="json")
    if detail.result is not None and report is None:
        data["result"]["final_report"] = None
    return data
