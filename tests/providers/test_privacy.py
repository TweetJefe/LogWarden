from dataclasses import replace

import httpx
import pytest
from pydantic import ValidationError

from logwarden.core.config import Settings
from logwarden.integrations.ollama import OllamaAdapter
from logwarden.integrations.openai_compatible import OpenAICompatibleAdapter
from logwarden.investigations.agents.runtime import AgentModel, run_agent
from logwarden.investigations.exceptions import ReportGenerationError
from logwarden.investigations.metrics import AnalysisTrace, Stage
from logwarden.providers.configuration import ProviderType
from logwarden.providers.factory import ModelFactory
from logwarden.providers.privacy import ExternalProviderBlocked, ProviderPrivacy
from tests.agents.provider import SPEC, agent_model

pytestmark = pytest.mark.anyio
LOCAL = ProviderPrivacy(local_only=True)


def test_local_policy_is_opt_in_and_cannot_be_weakened_per_run(monkeypatch):
    monkeypatch.delenv("LLM_LOCAL_ONLY", raising=False)
    monkeypatch.delenv("LLM_TRUST_DOCKER_HOST", raising=False)
    assert Settings(_env_file=None, database_url="unused").provider_privacy == ProviderPrivacy()
    monkeypatch.setenv("LLM_LOCAL_ONLY", "true")
    policy = Settings(_env_file=None, database_url="unused").provider_privacy
    assert policy == LOCAL and policy.for_run(False) == LOCAL
    assert ProviderPrivacy().for_run(True) == LOCAL
    monkeypatch.setenv("LLM_LOCAL_ONLY", "invalid")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, database_url="unused")


@pytest.mark.parametrize("base_url", [
    "http://127.0.0.1:11434/v1", "http://127.0.0.2/v1", "http://[::1]:8080/v1",
])
def test_loopback_endpoints(base_url):
    for kind in (ProviderType.OLLAMA, ProviderType.OPENAI_COMPATIBLE):
        assert LOCAL.endpoint(kind, base_url) == base_url
        assert LOCAL.endpoint(kind, "http://localhost:11434/v1") == "http://127.0.0.1:11434/v1"


@pytest.mark.parametrize("url", [
    None, "http://gpu:11434", "https://gateway.invalid/v1", "http://localhost.example.org",
    "http://192.168.1.1:11434", "http://10.1.2.3", "http://0.0.0.0", "http://[::]/v1",
    "http://[fd00::1]/v1", "https://user:pass@localhost/v1", "file:///tmp",
])
def test_only_loopback_allowed_by_default(url):
    with pytest.raises(ExternalProviderBlocked):
        LOCAL.endpoint(ProviderType.OLLAMA, url)


def test_docker_host_requires_explicit_trust(monkeypatch):
    docker = "http://host.docker.internal:11434/v1"
    with pytest.raises(ExternalProviderBlocked):
        LOCAL.endpoint(ProviderType.OLLAMA, docker)
    monkeypatch.setenv("LLM_TRUST_DOCKER_HOST", "true")
    policy = Settings(_env_file=None, database_url="unused", llm_local_only=True).provider_privacy
    assert policy.endpoint(ProviderType.OLLAMA, docker) == docker
    with pytest.raises(ExternalProviderBlocked):
        policy.endpoint(ProviderType.OLLAMA, "http://host.docker.internal.example.org/v1")
    with pytest.raises(ExternalProviderBlocked):
        policy.endpoint(ProviderType.OPENROUTER, docker)


@pytest.mark.parametrize("provider, model", [
    ("OpenRouter", "vendor/model"), ("unsupported", "model"), ("ollama", "qwen:cloud"),
    ("ollama", "QWEN-CLOUD "), ("openai-compatible", "https://remote.invalid"),
])
def test_local_policy_blocks_cloud_models_and_unknown_providers(provider, model):
    with pytest.raises(ExternalProviderBlocked):
        LOCAL.check_model(provider, model)


@pytest.mark.parametrize("adapter", [OllamaAdapter("http://remote.invalid/v1"), OpenAICompatibleAdapter("https://remote.invalid/v1")])
async def test_last_http_guard_runs_before_billing(adapter, monkeypatch):
    async def unexpected(self, request):
        pytest.fail("No network call expected")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", unexpected)
    model = AgentModel(ModelFactory([adapter]), adapter.name, "qwen", privacy=LOCAL)
    trace = AnalysisTrace()
    with pytest.raises(ReportGenerationError, match="local-only"), trace.measure(Stage.LOG):
        await run_agent(SPEC, "private input", model=model)
    assert trace.snapshot().steps[0].http_attempts == 0
    with pytest.raises(ReportGenerationError, match="local-only"):
        await run_agent(SPEC, "private input", model=replace(agent_model(), privacy=LOCAL))


async def test_local_client_does_not_follow_redirects_or_use_an_environment_proxy(monkeypatch):
    calls = []

    async def redirect(self, request):
        calls.append(request.url.host)
        return httpx.Response(307, headers={"Location": "https://remote.invalid/v1/chat/completions"})

    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid")
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid")
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", redirect)
    adapter = OllamaAdapter("http://127.0.0.1:11434/v1")
    model = AgentModel(ModelFactory([adapter]), adapter.name, "qwen", privacy=LOCAL)
    with pytest.raises(ReportGenerationError):
        await run_agent(SPEC, "private input", model=model)
    assert calls == ["127.0.0.1"]
