from uuid import uuid4

import httpx
import pytest

from logwarden.desktop.api import PAGE_SIZE, ApiError, DesktopApi
from logwarden.incidents.schemas import IncidentCreate
from logwarden.investigations.schemas import InvestigationCreate

DATE = "2026-01-02T03:04:05Z"


@pytest.mark.parametrize("suffix", ["/", "/api/v1/"])
def test_api_flow_uses_configured_prefix_and_scopes_history(suffix):
    incident_id, run_id = uuid4(), uuid4()
    incident = dict(id=str(incident_id), created_at=DATE, updated_at=DATE, service_name="payments",
                    error_code=500, description="timeouts")
    run = dict(id=str(run_id), incident_id=str(incident_id), status="pending", created_at=DATE,
               queued_at=None, started_at=None, finished_at=None, error_message=None,
               model_provider="local", model_name="log-errors")
    evidence = dict(investigation_id=str(run_id), service_name="payments", source_path="app.jsonl",
                    window_start=DATE, window_end=DATE, created_at=DATE, matched_count=1,
                    lines=[dict(line_number=9, raw_line='{"message":"timeout"}')])
    routes = {
        ("GET", "health"): {"status": "ok"}, ("GET", "incidents"): [incident], ("POST", "incidents"): incident,
        ("GET", "investigations"): [run], ("POST", "investigations"): run,
        ("POST", f"investigations/{run_id}/start"): {**run, "queued_at": DATE},
        ("GET", f"investigations/{run_id}"): {**run, "status": "completed", "result": {
            "analyzed_lines": 1, "errors": [{"line_number": 9, "level": "ERROR", "message": "timeout"}],
        }},
        ("GET", f"investigations/{run_id}/evidence"): evidence,
    }

    def serve(request):
        if request.url.path == "/prefix/health":
            route = "health"
        else:
            assert request.url.path.startswith("/prefix/api/v1/")
            route = request.url.path.removeprefix("/prefix/api/v1/")
            assert route != "health"
        if request.method == "GET" and route in {"incidents", "investigations"}:
            assert request.url.params["offset"] == str(PAGE_SIZE)
            assert request.url.params["limit"] == str(PAGE_SIZE + 1)
        if request.method == "GET" and route == "investigations":
            assert request.url.params["incident_id"] == str(incident_id)
        return httpx.Response(200, json=routes[request.method, route])

    api = DesktopApi(f"https://remote.test/prefix{suffix}", transport=httpx.MockTransport(serve))
    api.check()
    assert api.create_incident(IncidentCreate(**incident)).id == incident_id
    assert api.incidents(PAGE_SIZE)[0].id == incident_id
    data = InvestigationCreate(incident_id=incident_id, model_provider="local", model_name="log-errors")
    assert api.create_run(data).id == api.runs(incident_id, PAGE_SIZE)[0].id == run_id
    assert api.start(run_id).queued_at
    assert api.detail(run_id).result.errors[0].line_number == api.evidence(run_id).lines[0].line_number


@pytest.mark.parametrize("address", ["localhost:8000", "ftp://server", "https://user:password@server"])
def test_invalid_address(address):
    with pytest.raises(ApiError):
        DesktopApi(address)


def test_api_failure_and_unexpected_response():
    def unavailable(request):
        raise httpx.ConnectError("unavailable", request=request)

    for handler, message in [
        (unavailable, "недоступен"),
        (lambda _: httpx.Response(404, json={"detail": "Snapshot missing"}), "Snapshot missing"),
        (lambda _: httpx.Response(200, text="unexpected"), "формату"),
    ]:
        api = DesktopApi("http://server", transport=httpx.MockTransport(handler))
        with pytest.raises(ApiError, match=message):
            api.check()
