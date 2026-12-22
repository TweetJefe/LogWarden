import asyncio
from unittest.mock import AsyncMock

import asyncssh
import httpx
import pytest

from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.schemas import DeploymentPlan
from logwarden.deployment.state import FailureCode
from logwarden.deployment.tunnel import open_api_tunnel
from logwarden.desktop.api import DesktopApi

pytestmark = pytest.mark.anyio


@pytest.fixture
async def plan(server, api_server):
    server.forwarding.allowed = ("127.0.0.1", api_server.port)
    return DeploymentPlan(server=server.target, version="v1", api_port=api_server.port)


async def test_verified_loopback_forward_handles_desktop_requests_and_releases_port(
    plan, server, api_server, monkeypatch,
):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    monkeypatch.setenv("no_proxy", "")
    bind = asyncssh.SSHClientConnection.forward_local_port
    calls = []

    async def record(connection, *args):
        calls.append(args)
        return await bind(connection, *args)

    monkeypatch.setattr(asyncssh.SSHClientConnection, "forward_local_port", record)
    async with open_api_tunnel(server.connector, plan) as address:
        url = httpx.URL(address)
        assert url.host == "127.0.0.1" and url.scheme == "http" and url.port
        assert calls == [("127.0.0.1", 0, "127.0.0.1", api_server.port)]
        assert api_server.paths == ["/health", "/ready"]
        await asyncio.to_thread(DesktopApi(address).check)
        assert api_server.paths == ["/health", "/ready", "/health"]
        assert server.forwarding.requests == [("127.0.0.1", api_server.port, "127.0.0.1")] * 3
        assert all(b"authorization:" not in header.lower() for header in api_server.headers)
        assert not server.commands
    await asyncio.wait_for(server.closed.wait(), timeout=3)
    async with await asyncio.get_running_loop().create_server(asyncio.Protocol, url.host, url.port):
        pass


@pytest.mark.parametrize(("path", "status", "body"), [
    ("/health", 200, b'{"status":"error"}'),
    ("/ready", 200, b'{"status":"ok"}'),
    ("/ready", 503, b'{"status":"ready"}'),
    ("/health", 302, b'{"status":"ok"}'),
    ("/health", 200, b"sensitive-output"),
    ("/ready", 200, b"[]"),
    ("/ready", 200, b'{"status":"ready"}' + b" " * 4096),
])
async def test_invalid_api_response_closes_session_before_exposing_address(plan, server, api_server, path, status, body):
    api_server.responses[path] = (status, body)
    with pytest.raises(SSHError) as error:
        async with open_api_tunnel(server.connector, plan):
            pytest.fail("Unverified API connection")
    assert error.value.code == FailureCode.NOT_READY and "sensitive" not in str(error.value)
    assert api_server.paths == (["/health"] if path == "/health" else ["/health", "/ready"])
    await asyncio.wait_for(server.closed.wait(), timeout=3)


async def test_forwarding_denied_never_falls_back_to_direct_api(plan, server, api_server):
    server.forwarding.allowed = None
    with pytest.raises(SSHError) as error:
        async with open_api_tunnel(server.connector, plan):
            pytest.fail("Server rejected port forwarding")
    assert error.value.code == FailureCode.TUNNEL_FAILED
    assert server.forwarding.requests and not api_server.paths


@pytest.mark.parametrize(("failure", "code"), [
    (OSError("sensitive"), FailureCode.TUNNEL_FAILED),
    (TimeoutError(), FailureCode.TIMEOUT),
])
async def test_listener_failure_is_sanitized(plan, server, monkeypatch, failure, code):
    monkeypatch.setattr(asyncssh.SSHClientConnection, "forward_local_port", AsyncMock(side_effect=failure))
    with pytest.raises(SSHError) as error:
        async with open_api_tunnel(server.connector, plan):
            pytest.fail("Unexpected listener")
    assert error.value.code == code and "sensitive" not in str(error.value)
    await asyncio.wait_for(server.closed.wait(), timeout=3)


async def test_api_timeout_closes_tunnel(plan, server, monkeypatch):
    monkeypatch.setattr(httpx.AsyncClient, "send", AsyncMock(side_effect=httpx.ReadTimeout("private")))
    with pytest.raises(SSHError) as error:
        async with open_api_tunnel(server.connector, plan):
            pytest.fail("Unexpected API connection")
    assert error.value.code == FailureCode.TIMEOUT and "private" not in str(error.value)
    await asyncio.wait_for(server.closed.wait(), timeout=3)


async def test_tunnel_does_not_replace_caller_exception(plan, server):
    with pytest.raises(OSError, match="caller"):
        async with open_api_tunnel(server.connector, plan):
            raise OSError("caller")
    await asyncio.wait_for(server.closed.wait(), timeout=3)


async def test_cancellation_releases_tunnel_and_allows_reconnect(plan, server):
    opened = asyncio.Event()

    async def client():
        async with open_api_tunnel(server.connector, plan):
            opened.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(client())
    await asyncio.wait_for(opened.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.wait_for(server.closed.wait(), timeout=3)
    async with open_api_tunnel(server.connector, plan) as address:
        await asyncio.to_thread(DesktopApi(address).check)


async def test_disconnected_ssh_server_releases_local_listener(plan, server, monkeypatch):
    connections = []
    connect = asyncssh.connect

    async def record(*args, **kwargs):
        connection = await connect(*args, **kwargs)
        connections.append(connection)
        return connection

    monkeypatch.setattr(asyncssh, "connect", record)
    async with open_api_tunnel(server.connector, plan) as address:
        url = httpx.URL(address)
        for connection in tuple(server.connections):
            connection.abort()
        await asyncio.wait_for(connections[0].wait_closed(), timeout=3)
        async with await asyncio.get_running_loop().create_server(asyncio.Protocol, url.host, url.port):
            pass


async def test_session_rejects_invalid_ports_before_binding(server):
    async with server.connector.connect(server.target) as session:
        for port in (0, -1, 65536, True, "8000", 1.5):
            with pytest.raises(ValueError):
                async with session.forward_api(port):
                    pytest.fail("Invalid destination port")
    assert not server.forwarding.requests
