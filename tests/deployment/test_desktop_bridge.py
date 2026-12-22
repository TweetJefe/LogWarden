import json
from uuid import uuid4

import pytest

from logwarden.desktop.bridge import DesktopBridge
from logwarden.desktop.profiles import Profiles

pytestmark = pytest.mark.anyio
CREDENTIALS = {"username": "alex", "password": "test password"}


@pytest.fixture
def client(tmp_path):
    return DesktopBridge(Profiles(tmp_path))


@pytest.fixture
async def direct(client, api_server):
    api_server.responses.update({
        "/api/v1/auth/login": (200, b'{"access_token":"sample","refresh_token":"refresh","expires_in":900}'),
        "/api/v1/auth/me": (200, json.dumps({
            "id": str(uuid4()), "username": "alex", "role": "viewer", "is_active": True,
            "created_at": "2026-01-01T10:00:00Z", "updated_at": "2026-01-01T10:00:00Z", "last_login_at": None,
        }).encode()),
        "/api/v1/auth/logout": (204, b""),
    })
    return await client.dispatch({"action": "save", "server": {
        "kind": "direct", "name": "Local", "address": f"http://127.0.0.1:{api_server.port}/api/v1/",
    }})


@pytest.mark.parametrize("address", [
    "https://example.org:65536", "http://example.org", "https://user:pass@example.org", "file:///tmp/test", "https://host/path?token=test",
    "https://host/#private", "http://localhost.example.org", "http://127.0.0.1:0",
])
async def test_profile_rejects_bad_addresses(client, address):
    response = await client.handle({"action": "save", "server": {"kind": "direct", "name": "Test", "address": address}})
    assert response == {"error": "input"}
    assert await client.dispatch({"action": "servers"}) == []


async def test_saved_profile_edit_delete_and_stale_changes(client, direct, tmp_path):
    assert not direct["address"].endswith("/api/v1")
    assert Profiles(tmp_path).entries() == [direct]
    assert await client.handle({"action": "save", "server": dict(direct, name="LOCAL")}) == {"error": "duplicate"}
    updated = await client.dispatch({"action": "save", "server": dict(direct, name="Renamed"), "previous": direct})
    assert updated["id"] == direct["id"]
    assert await client.handle({"action": "remove", "server": direct}) == {"error": "storage"}
    assert await client.handle({"action": "login", "server": direct, "credentials": CREDENTIALS}) == {"error": "storage"}
    await client.dispatch({"action": "remove", "server": updated})
    assert Profiles(tmp_path).entries() == []


async def test_check_login_session_and_logout(client, direct, api_server, tmp_path):
    await client.dispatch({"action": "check", "server": direct})
    assert api_server.paths == ["/health", "/ready"]
    login = await client.dispatch({"action": "login", "server": direct, "credentials": CREDENTIALS})
    assert login["user"]["role"] == "viewer"
    assert login == await client.dispatch({"action": "refresh"})
    assert not {"access_token", "refresh_token", "password"}.intersection(json.dumps(login).split('"'))
    assert b"test password" not in (tmp_path / "endpoints.sqlite3").read_bytes()
    assert await client.handle({"action": "remove", "server": direct}) == {"error": "input"}
    await client.dispatch({"action": "logout"})
    assert api_server.paths[-1] == "/api/v1/auth/logout"
    assert await client.dispatch({"action": "session"}) is None


async def test_unreachable_server_still_allows_local_logout(client, direct, api_server):
    await client.dispatch({"action": "login", "server": direct, "credentials": CREDENTIALS})
    api_server.responses["/api/v1/auth/me"] = (503, b"")
    api_server.responses["/api/v1/auth/logout"] = (503, b"")
    assert await client.handle({"action": "refresh"}) == {"error": "unavailable"}
    assert await client.handle({"action": "logout"}) == {"error": "unavailable"}
    assert client.session() is None
    assert await client.dispatch({"action": "servers"}) == [direct]


async def test_refresh_failure_clears_session(client, direct, api_server):
    await client.dispatch({"action": "login", "server": direct, "credentials": CREDENTIALS})
    api_server.responses["/api/v1/auth/me"] = (401, b"")
    api_server.responses["/api/v1/auth/refresh"] = (401, b"")
    assert await client.handle({"action": "refresh"}) == {"error": "expired"}
    assert api_server.paths.count("/api/v1/auth/refresh") == 1
    assert client.session() is None


@pytest.mark.parametrize(("status", "code"), [(401, "credentials"), (429, "limited"), (503, "unavailable")])
async def test_login_errors_are_sanitized(client, direct, api_server, status, code):
    api_server.responses["/api/v1/auth/login"] = (status, b"private details")
    assert await client.handle({"action": "login", "server": direct, "credentials": CREDENTIALS}) == {"error": code}
    assert client.session() is None


async def test_signed_in_via_verified_tunnel(client, direct, server, api_server, monkeypatch):
    server.forwarding.allowed = ("127.0.0.1", api_server.port)
    ssh = await client.dispatch({"action": "save", "server": {
        "kind": "ssh", "name": "Tunnel", "server": server.target.model_dump(), "api_port": api_server.port,
        "private_key": str(server.connector.private_key),
    }})
    monkeypatch.setattr("logwarden.desktop.bridge.AsyncSSHConnector", lambda **kwargs: server.connector)
    try:
        session = await client.dispatch({"action": "login", "server": ssh, "credentials": CREDENTIALS})
        assert session["server"] == ssh and session["user"]["username"] == "alex"
        assert api_server.paths[:2] == ["/health", "/ready"]
    finally:
        await client.close()
    assert api_server.paths[-1] == "/api/v1/auth/logout"
    assert not server.commands
