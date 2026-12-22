import asyncio
import json
from uuid import uuid4

import pytest

from logwarden.auth.schemas import LoginRequest
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.state import FailureCode
from logwarden.desktop.api import ApiError, SessionExpired
from logwarden.desktop.server_connection import ServerConnection
from logwarden.desktop.server_profiles import ServerProfile

pytestmark = pytest.mark.anyio


@pytest.fixture
async def profile(server, api_server):
    server.forwarding.allowed = ("127.0.0.1", api_server.port)
    api_server.responses.update({
        "/api/v1/auth/login": (200, b'{"access_token":"sample","refresh_token":"refresh","expires_in":900}'),
        "/api/v1/auth/me": (200, json.dumps({
            "id": str(uuid4()), "username": "alex", "role": "viewer", "is_active": True,
            "created_at": "2026-01-01T10:00:00Z", "updated_at": "2026-01-01T10:00:00Z", "last_login_at": None,
        }).encode()),
        "/api/v1/auth/logout": (204, b""),
    })
    return ServerProfile(
        name="Payments", server=server.target, private_key=server.connector.private_key, api_port=api_server.port,
    )


def connection(profile, server):
    return ServerConnection(profile, server.connector, LoginRequest(username="alex", password="test password"))


async def test_profile_check_does_not_login_or_launch_commands(profile, server, api_server):
    check = ServerConnection(profile, server.connector, None)
    await asyncio.wait_for(asyncio.to_thread(check.run), 10)
    await asyncio.wait_for(server.closed.wait(), 3)
    assert api_server.paths == ["/health", "/ready"]
    assert not server.commands and not check.ready.done()


async def test_ssh_login_logout_and_reconnect(profile, server, api_server):
    for _ in range(2):
        tunnel = connection(profile, server)
        task = asyncio.create_task(asyncio.to_thread(tunnel.run))
        try:
            api = await asyncio.wait_for(asyncio.wrap_future(tunnel.ready), 10)
            assert api.profile.username == "alex"
            assert api_server.paths[-4:] == ["/health", "/ready", "/api/v1/auth/login", "/api/v1/auth/me"]
            assert b"authorization: bearer sample" in api_server.headers[-1].lower()
            await asyncio.to_thread(api.logout)
            assert api_server.paths[-1] == "/api/v1/auth/logout"
        finally:
            tunnel.close()
            await asyncio.wait_for(task, 5)
        with pytest.raises(SessionExpired):
            await asyncio.to_thread(api.check)
    assert not server.commands and len(api_server.paths) == 10


async def test_ssh_disconnect_invalidates_saved_api(profile, server, api_server):
    tunnel = connection(profile, server)
    task = asyncio.create_task(asyncio.to_thread(tunnel.run))
    try:
        api = await asyncio.wait_for(asyncio.wrap_future(tunnel.ready), 10)
        for conn in tuple(server.connections):
            conn.abort()
        with pytest.raises(SSHError) as error:
            await asyncio.wait_for(task, 5)
        assert error.value.code == FailureCode.CONNECTION
        with pytest.raises(SessionExpired):
            await asyncio.to_thread(api.refresh_profile)
        assert api_server.paths.count("/api/v1/auth/me") == 1
    finally:
        tunnel.close()


async def test_invalid_login_closes_session(profile, server, api_server):
    api_server.responses["/api/v1/auth/login"] = (401, b"private response")
    tunnel = connection(profile, server)
    with pytest.raises(ApiError) as error:
        await asyncio.wait_for(asyncio.to_thread(tunnel.run), 10)
    assert "private" not in str(error.value)
    await asyncio.wait_for(server.closed.wait(), 3)
    assert not tunnel.ready.done()


async def test_failed_probe_prevents_login(profile, server, api_server):
    api_server.responses["/ready"] = (503, b"not ready")
    tunnel = connection(profile, server)
    with pytest.raises(SSHError) as error:
        await asyncio.wait_for(asyncio.to_thread(tunnel.run), 10)
    assert error.value.code == FailureCode.NOT_READY
    assert api_server.paths == ["/health", "/ready"]
    assert not tunnel.ready.done()


async def test_cancel_during_probe(profile, server, api_server):
    api_server.paused = True
    tunnel = connection(profile, server)
    task = asyncio.create_task(asyncio.to_thread(tunnel.run))
    try:
        await asyncio.wait_for(api_server.started.wait(), 8)
    finally:
        tunnel.close()
        await asyncio.wait_for(task, 5)
    assert not tunnel.ready.done() and api_server.paths == ["/health"]
    await asyncio.wait_for(server.closed.wait(), 3)
