import json
from uuid import uuid4

import pytest

from logwarden.desktop.bridge import DesktopBridge
from logwarden.desktop.profiles import Profiles
from logwarden.desktop.workspace import PERMISSIONS

pytestmark = pytest.mark.anyio


@pytest.fixture
async def viewer(tmp_path, api_server):
    api_server.responses.update({
        "/api/v1/auth/login": (200, b'{"access_token":"sample","refresh_token":"refresh","expires_in":900}'),
        "/api/v1/auth/me": (200, json.dumps({
            "id": str(uuid4()), "username": "alex", "role": "viewer", "is_active": True,
            "created_at": "2026-01-01T10:00:00Z", "updated_at": "2026-01-01T10:00:00Z", "last_login_at": None,
        }).encode()),
        "/api/v1/auth/logout": (204, b""),
    })
    client = DesktopBridge(Profiles(tmp_path))
    server = await client.dispatch({"action": "save", "server": {
        "kind": "direct", "name": "Local", "address": f"http://127.0.0.1:{api_server.port}",
    }})
    await client.dispatch({
        "action": "login", "server": server, "credentials": {"username": "alex", "password": "test password"},
    })
    try:
        yield client
    finally:
        await client.close()


async def test_workspace_requires_session(tmp_path):
    client = DesktopBridge(Profiles(tmp_path))
    for action in PERMISSIONS:
        assert await client.handle({"action": action}) == {"error": "expired"}


async def test_viewer_cannot_run_or_inspect_analysis(viewer, api_server):
    paths = list(api_server.paths)
    for action in PERMISSIONS.keys() - {"incidents", "incident", "runs"}:
        assert await viewer.handle({"action": action}) == {"error": "denied"}
    assert api_server.paths == paths


async def test_invalid_queries_rejected_before_request(viewer, api_server):
    paths = list(api_server.paths)
    for payload in [
        {"action": "incidents", "offset": -1},
        {"action": "incidents", "limit": 100},
        {"action": "incidents", "status": "invalid"},
        {"action": "runs", "incidentId": "invalid"},
        {"action": "incident", "id": "invalid"},
    ]:
        assert await viewer.handle(payload) == {"error": "input"}
    assert api_server.paths == paths


async def test_error_does_not_expose_server_details(viewer, api_server):
    key = str(uuid4())
    api_server.responses[f"/api/v1/incidents/{key}"] = (404, b'{"detail":"sensitive"}')
    assert await viewer.handle({"action": "incident", "id": key}) == {"error": "notFound"}
