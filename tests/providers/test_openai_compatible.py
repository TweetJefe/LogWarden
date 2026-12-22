import asyncio
import json

import httpx
import pytest
from pydantic import SecretStr, ValidationError
from pydantic_ai import Agent

from logwarden.core.config import Settings
from logwarden.desktop.app import format_agent_metrics
from logwarden.integrations.openai_compatible import OpenAICompatibleAdapter
from logwarden.investigations.agents.runtime import AgentModel, run_agent
from logwarden.investigations.exceptions import ReportGenerationError
from logwarden.investigations.metrics import AnalysisTrace, Stage
from logwarden.providers.contracts import ModelRequest, PriceLimits
from logwarden.providers.factory import ModelFactory, UnsupportedPriceLimitsError
from tests.agents.provider import SPEC, Analysis, completion

pytestmark = pytest.mark.anyio
BASE = "https://gateway.invalid/team/v1"
MODEL = "Team/Model-7B"


def agent_model(adapter, name=MODEL):
    return AgentModel(factory=ModelFactory([adapter]), provider=adapter.name, model_name=name, trust_env=False)


def answer(request, content='{"summary":"done"}'):
    return httpx.Response(200, json={
        "id": "test", "object": "chat.completion", "created": 1720000000,
        "model": json.loads(request.content)["model"],
        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": 25, "completion_tokens": 12, "total_tokens": 37, "cost": 100},
    })


@pytest.mark.parametrize("value, expected", [
    ("", None), ("  ", None), ("http://localhost:1234", "http://localhost:1234/v1"),
    (BASE + "/", BASE), ("https://gateway.invalid/custom", "https://gateway.invalid/custom"),
])
def test_worker_configuration(monkeypatch, value, expected):
    monkeypatch.setenv("OPENAI_COMPATIBLE_BASE_URL", value)
    monkeypatch.setenv("OPENAI_COMPATIBLE_API_KEY", "worker-only")
    monkeypatch.setenv("OPENAI_COMPATIBLE_OUTPUT_MODE", "tool")
    settings = Settings(_env_file=None, database_url="unused")
    assert settings.openai_compatible_base_url == expected
    assert settings.openai_compatible_output_mode == "tool"
    assert settings.openai_compatible_api_key.get_secret_value() == "worker-only"
    assert "worker-only" not in repr(settings)


@pytest.mark.parametrize("url", [
    "file:///tmp", "http://u:p@localhost", BASE + "?key=x", BASE + "#x", BASE + "/chat/completions/",
])
def test_reject_invalid_worker_url(url):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, database_url="unused", openai_compatible_base_url=url)


@pytest.mark.parametrize("mode", ["native", "tool", "prompted"])
async def test_worker_selects_output_mode_and_tracks_tokens(monkeypatch, mode):
    calls = []

    async def send(self, request):
        calls.append(request)
        return completion(request, {"summary": "done"}) if mode == "tool" else answer(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    model = agent_model(OpenAICompatibleAdapter(BASE, SecretStr("dedicated"), mode))
    trace = AnalysisTrace()
    with trace.measure(Stage.LOG):
        assert await run_agent(SPEC, "Analyze a timeout", model=model) == Analysis(summary="done")
    request, = calls
    assert str(request.url) == BASE + "/chat/completions"
    assert request.headers["authorization"] == "Bearer dedicated"
    body = json.loads(request.content)
    assert body["model"] == MODEL and "provider" not in body
    assert body["max_completion_tokens"] == SPEC.max_tokens
    assert "dedicated" not in request.content.decode() and "dedicated" not in repr(model)
    if mode == "native":
        assert body["response_format"]["type"] == "json_schema"
        assert "summary" in body["response_format"]["json_schema"]["schema"]["properties"]
    elif mode == "tool":
        assert body["tools"][0]["type"] == "function"
    else:
        assert "tools" not in body and "response_format" not in body
        assert "summary" in str(body["messages"])
    metrics = trace.snapshot()
    assert metrics.cost is None and metrics.accounted_cost is None
    if mode != "tool":
        step, = metrics.steps
        assert (step.http_attempts, step.input_tokens, step.output_tokens) == (1, 25, 12)
    text = format_agent_metrics(metrics, model.provider)
    assert "OpenAI" in text and "OpenRouter" not in text and "credits" not in text


async def test_shared_transport_keeps_credentials_isolated(monkeypatch):
    for name in ("OPENAI_API_KEY", "OPENAI_ADMIN_KEY", "OPENAI_ORG_ID", "OPENAI_PROJECT_ID", "OPENROUTER_API_KEY"):
        monkeypatch.setenv(name, "unrelated")
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", "Authorization: Bearer unrelated\nX-Private: unrelated")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://unused.invalid")
    calls = {}

    async def send(request):
        calls[request.url.host] = request.headers
        return answer(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as client:
        async def analyze(host, key):
            adapter = OpenAICompatibleAdapter(f"https://{host}/v1", key)
            assert "dedicated" not in repr(adapter)
            request = ModelRequest(provider=adapter.name, model_name=MODEL, max_tokens=125)
            prepared = ModelFactory([adapter]).create(request, client=client)
            agent = Agent(prepared.model, output_type=Analysis, model_settings=prepared.settings, retries=0)
            assert (await agent.run("input")).output == Analysis(summary="done")

        await asyncio.gather(
            analyze("first.invalid", SecretStr("dedicated")), analyze("second.invalid", None),
            analyze("third.invalid", SecretStr("  ")),
        )
        assert not client.is_closed
    assert calls["first.invalid"].get_list("authorization") == ["Bearer dedicated"]
    assert "authorization" not in calls["second.invalid"] and "authorization" not in calls["third.invalid"]
    assert all("unrelated" not in str(headers.raw) for headers in calls.values())


async def test_no_default_endpoint_or_implicit_price_support(monkeypatch):
    async def unexpected(self, request):
        pytest.fail("No network call expected")

    monkeypatch.setenv("OPENAI_BASE_URL", "https://unused.invalid")
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", unexpected)
    with pytest.raises(ReportGenerationError, match="OPENAI_COMPATIBLE_BASE_URL"):
        await run_agent(SPEC, "input", model=agent_model(OpenAICompatibleAdapter()))
    adapter = OpenAICompatibleAdapter(BASE)
    with pytest.raises(ReportGenerationError, match="model identifier"):
        await run_agent(SPEC, "input", model=agent_model(adapter, "https://other.invalid"))
    request = ModelRequest(
        provider=adapter.name, model_name=MODEL, max_tokens=125,
        price_limits=PriceLimits(prompt_per_million=1, completion_per_million=5),
    )
    async with httpx.AsyncClient() as client:
        with pytest.raises(UnsupportedPriceLimitsError):
            ModelFactory([adapter]).create(request, client=client)


@pytest.mark.parametrize("status", [200, 401, 429, 503])
async def test_failure_does_not_retry_or_expose_data(monkeypatch, status):
    calls = []

    async def send(self, request):
        calls.append(request)
        if status == 200:
            return answer(request, "private output")
        return httpx.Response(status, json={"error": {"message": "private output"}})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    model = agent_model(OpenAICompatibleAdapter(BASE, SecretStr("dedicated")))
    with pytest.raises(ReportGenerationError) as error:
        await run_agent(SPEC, "private input", model=model)
    assert len(calls) == 1
    assert "OpenAI-compatible" in str(error.value)
    assert all(item not in str(error.value) for item in ("private", "dedicated", BASE))
    if status != 200:
        assert f"HTTP {status}" in str(error.value)
