import asyncio

import httpx
import pytest
from pydantic import SecretStr

from logwarden.providers import probe
from logwarden.providers.schemas import ProviderSettings

pytestmark = pytest.mark.anyio
LOCAL = ProviderSettings(name="Local", provider_type="ollama", base_url="http://local:11434")
ROUTER = ProviderSettings(name="Cloud", provider_type="openrouter")
KEY = SecretStr("private-test-key")


@pytest.fixture
def respond(monkeypatch):
    def install(value):
        async def send(self, request):
            if isinstance(value, Exception):
                raise value
            return value

        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)

    return install


@pytest.mark.parametrize("code, expected", [
    (401, "invalid_key"), (402, "insufficient_credits"), (403, "forbidden"),
    (404, "endpoint_not_found"), (408, "timeout"), (429, "rate_limited"),
    (500, "provider_error"), (504, "timeout"),
])
async def test_http_failure_does_not_expose_provider_body(respond, code, expected):
    respond(httpx.Response(code, json={"error": KEY.get_secret_value()}))
    result = await probe.check_connection(ROUTER, KEY)
    assert result.status == expected and result.latency_ms >= 0
    assert KEY.get_secret_value() not in result.model_dump_json()


@pytest.mark.parametrize("error, expected", [
    (httpx.ConnectTimeout, "timeout"), (httpx.ReadTimeout, "timeout"),
    (httpx.ConnectError, "unreachable"), (httpx.RemoteProtocolError, "unreachable"),
])
async def test_network_failure(respond, error, expected):
    respond(error(KEY.get_secret_value()))
    result = await probe.check_connection(LOCAL, KEY)
    assert result.status == expected and KEY.get_secret_value() not in result.model_dump_json()


@pytest.mark.parametrize("settings, payload", [
    (LOCAL, {"data": {}}), (LOCAL, {"data": [{}]}), (LOCAL, {"data": [{"id": " "}]}),
    (LOCAL, {"data": [], "error": "failed"}), (ROUTER, {"data": []}), (ROUTER, {"data": {}}),
    (ROUTER, None),
])
async def test_reject_unexpected_payloads(respond, settings, payload):
    respond(httpx.Response(200, json=payload))
    assert (await probe.check_connection(settings, KEY)).status == "invalid_response"


async def test_missing_credentials_on_a_protected_model_server(respond):
    respond(httpx.Response(401))
    assert (await probe.check_connection(LOCAL, None)).status == "missing_key"


async def test_no_redirect_or_retry(monkeypatch):
    calls = []

    async def send(self, request):
        calls.append(request)
        return httpx.Response(307, headers={"Location": "https://other.invalid/private"})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    assert (await probe.check_connection(LOCAL, KEY)).status == "provider_error"
    assert len(calls) == 1


async def test_stream_limited_before_parsing(respond, monkeypatch):
    monkeypatch.setattr(probe, "MAX_RESPONSE_BYTES", 10)

    async def chunks():
        yield b'{"data":'
        yield b'[]}'
        pytest.fail("Read past the response limit")

    respond(httpx.Response(200, content=chunks()))
    assert (await probe.check_connection(LOCAL, None)).status == "invalid_response"


async def test_total_timeout_includes_body(respond, monkeypatch):
    monkeypatch.setattr(probe, "TIMEOUT_SECONDS", 0.05)

    async def slow():
        yield b'{"data":'
        await asyncio.sleep(1)
        yield b'[]}'

    respond(httpx.Response(200, content=slow()))
    assert (await probe.check_connection(LOCAL, None)).status == "timeout"
