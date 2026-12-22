import json

import httpx
import pytest
from pydantic import ValidationError

from logwarden.core.config import DEFAULT_OLLAMA_BASE_URL, Settings
from logwarden.desktop.app import format_agent_metrics
from logwarden.integrations.ollama import OllamaAdapter
from logwarden.investigations.agents.runtime import AgentModel, run_agent
from logwarden.investigations.exceptions import ReportGenerationError
from logwarden.investigations.metrics import AnalysisTrace, Stage
from logwarden.providers.contracts import ModelRequest, PriceLimits
from logwarden.providers.factory import ModelFactory, UnsupportedPriceLimitsError
from tests.agents.provider import SPEC, Analysis

pytestmark = pytest.mark.anyio
MODEL = "qwen2.5:7b"


def model(name=MODEL):
    adapter = OllamaAdapter(DEFAULT_OLLAMA_BASE_URL)
    return AgentModel(factory=ModelFactory([adapter]), provider=adapter.name, model_name=name, trust_env=False)


@pytest.mark.parametrize("suffix", ["", "/", "/v1", "/v1/"])
def test_worker_ollama_url(monkeypatch, suffix):
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://ollama:11434" + suffix)
    settings = Settings(_env_file=None, database_url="unused")
    assert settings.ollama_base_url == "http://ollama:11434/v1"


@pytest.mark.parametrize("url", [
    "file:///tmp", "http://user:pass@localhost", "http://localhost/api", "https://server/?key=x", "http://host/#x",
])
def test_invalid_worker_url(url):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, database_url="unused", ollama_base_url=url)


async def test_native_json_schema_and_usage_without_cloud_credentials(monkeypatch):
    requests = []

    async def send(self, request):
        requests.append(request)
        return httpx.Response(200, json={
            "id": "test", "object": "chat.completion", "created": 1720000000, "model": MODEL,
            "choices": [{"index": 0, "finish_reason": "stop", "message": {
                "role": "assistant", "content": json.dumps({"summary": "done"}),
            }}],
            "usage": {"prompt_tokens": 21, "completion_tokens": 7, "total_tokens": 28, "cost": 100},
        })

    for variable in ("OLLAMA_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.setenv(variable, "private-key")
    monkeypatch.setenv("OLLAMA_BASE_URL", "https://unused.invalid")
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", "Authorization: Bearer private-key\nX-Private: private-key")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "private-key")
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    trace = AnalysisTrace()
    with trace.measure(Stage.LOG):
        output = await run_agent(SPEC, "Analyze a timeout", model=model())
    assert output == Analysis(summary="done")
    request, = requests
    assert str(request.url) == DEFAULT_OLLAMA_BASE_URL + "/chat/completions"
    assert "private-key" not in str(request.headers.raw)
    body = json.loads(request.content)
    assert body["model"] == MODEL and "provider" not in body and "tools" not in body
    assert body["response_format"]["type"] == "json_schema"
    assert "summary" in body["response_format"]["json_schema"]["schema"]["properties"]
    assert body.get("max_completion_tokens", body.get("max_tokens")) == SPEC.max_tokens
    metrics = trace.snapshot()
    step, = metrics.steps
    assert (step.http_attempts, step.input_tokens, step.output_tokens) == (1, 21, 7)
    assert metrics.cost is None and metrics.accounted_cost is None
    text = format_agent_metrics(metrics, "Ollama")
    assert "Ollama" in text and "OpenRouter" not in text and "credits" not in text


async def test_factory_rejects_price_limits_for_ollama():
    request = ModelRequest(
        provider="ollama", model_name=MODEL, max_tokens=125,
        price_limits=PriceLimits(prompt_per_million=1, completion_per_million=5),
    )
    async with httpx.AsyncClient() as client:
        with pytest.raises(UnsupportedPriceLimitsError):
            model().factory.create(request, client=client)


@pytest.mark.parametrize("name", ["example:cloud", "example:70B-CLOUD", "https://other.invalid/model"])
async def test_cloud_model_or_url_rejected_before_request(monkeypatch, name):
    async def unexpected(self, request):
        pytest.fail("No network call expected")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", unexpected)
    with pytest.raises(ReportGenerationError, match="local Ollama model"):
        await run_agent(SPEC, "input", model=model(name))


@pytest.mark.parametrize("status", [404, 429, 503])
async def test_provider_error_does_not_retry_or_expose_response(monkeypatch, status):
    requests = []

    async def send(self, request):
        requests.append(request)
        return httpx.Response(status, json={"error": {"message": "private data"}})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    with pytest.raises(ReportGenerationError) as error:
        await run_agent(SPEC, "input", model=model())
    assert str(error.value) == f"Ollama request failed (HTTP {status})"
    assert len(requests) == 1
