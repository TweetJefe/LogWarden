import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import httpx
import pytest

from logwarden.auth.permissions import Permission
from logwarden.desktop.api import PAGE_SIZE, ApiError, DesktopApi, SessionExpired
from logwarden.incidents.schemas import IncidentCreate
from logwarden.investigations.schemas import InvestigationCreate

DATE = "2026-01-02T03:04:05Z"
TOKENS = {"access_token": "first", "refresh_token": "refresh", "expires_in": 600}
PROFILE = {
    "id": str(uuid4()), "username": "alex", "role": "engineer", "is_active": True,
    "created_at": DATE, "updated_at": DATE, "last_login_at": DATE,
}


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
        ("POST", "auth/login"): TOKENS, ("GET", "auth/me"): PROFILE,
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
        if route in {"health", "auth/login"}:
            assert "authorization" not in request.headers
        else:
            assert request.headers["authorization"] == "Bearer first"
        if request.method == "GET" and route in {"incidents", "investigations"}:
            assert request.url.params["offset"] == str(PAGE_SIZE)
            assert request.url.params["limit"] == str(PAGE_SIZE + 1)
        if request.method == "GET" and route == "investigations":
            assert request.url.params["incident_id"] == str(incident_id)
        return httpx.Response(200, json=routes[request.method, route])

    api = DesktopApi(f"https://remote.test/prefix{suffix}", transport=httpx.MockTransport(serve))
    api.check()
    api.login("alex", "sample")
    assert api.allows(Permission.INVESTIGATION_START)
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


def test_desktop_refresh_is_serialized_and_logout_clears_session():
    refreshed = []

    def serve(request):
        path = request.url.path.removeprefix("/api/v1/")
        if path == "auth/login":
            assert json.loads(request.content) == {"username": "alex", "password": "sample"}
            return httpx.Response(200, json=TOKENS)
        if path == "auth/me":
            return httpx.Response(200, json={**PROFILE, "role": "viewer"})
        if path == "auth/refresh":
            assert "authorization" not in request.headers
            refreshed.append(json.loads(request.content))
            return httpx.Response(200, json={**TOKENS, "access_token": "second", "refresh_token": "new"})
        if path == "incidents" and request.headers["authorization"] == "Bearer first":
            return httpx.Response(401)
        assert request.headers["authorization"] == "Bearer second"
        if path == "auth/logout":
            return httpx.Response(204)
        assert path == "incidents"
        return httpx.Response(200, json=[])

    api = DesktopApi("http://127.0.0.1:8000", transport=httpx.MockTransport(serve))
    api.login("alex", "sample")
    assert not api.allows(Permission.INVESTIGATION_START)
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(api.incidents, [0, 25])) == [[], []]
    assert refreshed == [{"refresh_token": "refresh"}]
    api.logout()
    assert api.profile is None
    with pytest.raises(SessionExpired):
        api.incidents(0)


@pytest.mark.parametrize("status", [401, 403])
def test_desktop_reacts_to_access_errors(status):
    def serve(request):
        path = request.url.path.removeprefix("/api/v1/")
        if path == "auth/login":
            return httpx.Response(200, json=TOKENS)
        if path == "auth/me":
            return httpx.Response(200, json=PROFILE)
        if path == "auth/refresh":
            assert status == 401
            return httpx.Response(401)
        return httpx.Response(status)

    api = DesktopApi("https://remote.test", transport=httpx.MockTransport(serve))
    api.login("alex", "sample")
    with pytest.raises(SessionExpired if status == 401 else ApiError):
        api.incidents(0)
    assert (api.profile is None) == (status == 401)


def test_remote_login_requires_https():
    api = DesktopApi("http://remote.test", transport=httpx.MockTransport(lambda _: pytest.fail()))
    with pytest.raises(ApiError, match="HTTPS"):
        api.login("alex", "sample")


def test_login_rate_limit_shows_retry_delay():
    def serve(request):
        return httpx.Response(429, headers={"Retry-After": "42"})

    api = DesktopApi("https://remote.test", transport=httpx.MockTransport(serve))
    with pytest.raises(ApiError, match="42"):
        api.login("alex", "sample")
    assert api.profile is None
