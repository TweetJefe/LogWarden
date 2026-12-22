import pytest
from fastapi.testclient import TestClient

from logwarden.main import app


def test_openapi_exposes_v1_and_unversioned_health_checks():
    with TestClient(app) as client:
        response = client.get("/openapi.json")
    assert response.status_code == 200
    paths = response.json()["paths"]
    assert {path for path in paths if not path.startswith("/api/v1/")} == {"/health", "/ready"}
    assert {
        "/api/v1/auth/login",
        "/api/v1/incidents",
        "/api/v1/incidents/{incident_id}",
        "/api/v1/investigations",
        "/api/v1/investigations/{investigation_id}",
        "/api/v1/investigations/{investigation_id}/start",
        "/api/v1/investigations/{investigation_id}/evidence",
        "/api/v1/investigations/{investigation_id}/report",
    } <= paths.keys()
    download = paths["/api/v1/investigations/{investigation_id}/report"]["get"]
    content = download["responses"]["200"]["content"]
    assert content["application/json"]["schema"]["$ref"] == "#/components/schemas/Report"
    assert content["text/markdown"]["schema"]["type"] == "string"


@pytest.mark.parametrize(
    "method,path",
    [
        ("POST", "/auth/login"),
        ("GET", "/incidents"),
        ("GET", "/investigations"),
        ("GET", "/api/v1/health"),
        ("GET", "/api/v1/ready"),
    ],
)
def test_routes_not_registered_under_wrong_prefix(method, path):
    with TestClient(app) as client:
        response = client.request(method, path, follow_redirects=False)
    assert response.status_code == 404
