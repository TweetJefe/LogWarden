import json
from dataclasses import dataclass, field
from decimal import Decimal

import httpx
import pytest
from pydantic import BaseModel, ValidationError
from pydantic_ai import Agent
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from logwarden.investigations.agents.prompts import AgentSpec
from logwarden.investigations.agents.runtime import AgentModel, run_agent
from logwarden.investigations.metrics import AnalysisTrace, Stage
from logwarden.providers.contracts import ModelProvider, ModelRequest, PriceLimits
from logwarden.providers.factory import ModelFactory, UnknownProviderError, UnsupportedPriceLimitsError

pytestmark = pytest.mark.anyio


class Output(BaseModel):
    summary: str


@dataclass
class FakeProvider:
    name: str
    supports_price_limits: bool = False
    cost: Decimal | None = None
    created: list[tuple[str, httpx.AsyncClient, PriceLimits | None]] = field(default_factory=list)

    def create_model(
        self, model_name: str, *, client: httpx.AsyncClient, price_limits: PriceLimits | None,
    ) -> FunctionModel:
        self.created.append((model_name, client, price_limits))

        async def respond(messages, info):
            response = await client.post(
                "https://test.invalid/generate", json={"model": model_name, "limit": info.model_settings["max_tokens"]},
            )
            return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, response.json())])

        return FunctionModel(respond, model_name=model_name)

    async def response_cost(self, response: httpx.Response) -> Decimal | None:
        return self.cost


async def test_agent_runtime_uses_selected_provider_for_model_and_cost(monkeypatch):
    calls = []

    async def send(self, request):
        calls.append(request)
        return httpx.Response(200, json={"summary": "independent"})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    provider = FakeProvider("alternative", cost=Decimal("0.003"))
    model = AgentModel(factory=ModelFactory([provider]), provider=provider.name, model_name="vendor/test")
    spec = AgentSpec(name="test_v1", task="Summarize", output_type=Output, max_tokens=125)
    trace = AnalysisTrace(max_output_tokens=80)
    with trace.measure(Stage.LOG):
        output = await run_agent(spec, "input", model=model)
    assert output == Output(summary="independent")
    request, = calls
    assert json.loads(request.content) == {"model": "vendor/test", "limit": 80}
    assert "authorization" not in request.headers
    assert trace.snapshot().cost.credits == provider.cost
    assert trace.snapshot().steps[0].http_attempts == 1
    assert provider.created[0][1].is_closed


async def test_selected_provider_uses_worker_client_and_structured_output():
    calls = []

    async def send(request):
        calls.append(request)
        return httpx.Response(200, json={"summary": "done"})

    selected = FakeProvider("Primary", supports_price_limits=True, cost=Decimal("0.001"))
    other = FakeProvider("secondary")
    providers: list[ModelProvider] = [other, selected]
    factory = ModelFactory(providers)
    prices = PriceLimits(prompt_per_million=2, completion_per_million=6)
    request = ModelRequest(provider=" PRIMARY ", model_name=" Vendor/Model:free ", max_tokens=125, price_limits=prices)
    costs = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as client:
        prepared = factory.create(request, client=client)
        assert not calls and not other.created
        assert selected.created == [("Vendor/Model:free", client, prices)]

        async def capture(response):
            costs.append(await prepared.response_cost(response))

        client.event_hooks["response"].append(capture)
        agent = Agent(prepared.model, model_settings=prepared.settings, output_type=Output, retries=0)
        result = await agent.run("Analyze a test incident")
        assert result.output == Output(summary="done")
        assert not client.is_closed
    assert client.is_closed
    assert costs == [Decimal("0.001")]
    sent, = calls
    assert json.loads(sent.content) == {"model": "Vendor/Model:free", "limit": 125}


async def test_same_model_on_two_providers_keeps_costs_and_limits_separate():
    first = FakeProvider("one", cost=Decimal(0))
    second = FakeProvider("two")
    factory = ModelFactory([first, second])
    async with httpx.AsyncClient() as client:
        a = factory.create(ModelRequest(provider="one", model_name="shared", max_tokens=10), client=client)
        b = factory.create(ModelRequest(provider="two", model_name="shared", max_tokens=20), client=client)
        assert a.model is not b.model
        a.settings["max_tokens"] = 999
        assert a.settings["max_tokens"] == 10 and b.settings["max_tokens"] == 20
        assert await a.response_cost(httpx.Response(200)) == 0
        assert await b.response_cost(httpx.Response(200)) is None


async def test_missing_provider_or_unsupported_price_limits_never_redirect():
    provider = FakeProvider("configured")
    factory = ModelFactory([provider])
    async with httpx.AsyncClient() as client:
        for name in ("missing", "local"):
            with pytest.raises(UnknownProviderError):
                factory.create(ModelRequest(provider=name, model_name="model", max_tokens=1), client=client)
        prices = PriceLimits(prompt_per_million=0, completion_per_million=0)
        request = ModelRequest(provider="configured", model_name="model", max_tokens=1, price_limits=prices)
        with pytest.raises(UnsupportedPriceLimitsError):
            factory.create(request, client=client)
    assert not provider.created


async def test_provider_cannot_delegate_model_selection_to_a_string(monkeypatch):
    provider = FakeProvider("one")
    monkeypatch.setattr(provider, "create_model", lambda *args, **kwargs: "other:model")
    factory = ModelFactory([provider])
    request = ModelRequest(provider="one", model_name="model", max_tokens=10)
    async with httpx.AsyncClient() as client:
        with pytest.raises(TypeError, match="model instance"):
            factory.create(request, client=client)


def test_registration_rejects_duplicate_and_reserved_names():
    with pytest.raises(ValueError, match="Duplicate"):
        ModelFactory([FakeProvider("one"), FakeProvider(" ONE ")])
    with pytest.raises(ValueError, match="local"):
        ModelFactory([FakeProvider("LOCAL")])


@pytest.mark.parametrize("changes", [
    {"provider": "  "}, {"provider": "https://example.org"}, {"model_name": " "},
    {"max_tokens": 0}, {"max_tokens": True}, {"price_limits": {"prompt_per_million": -1, "completion_per_million": 2}},
    {"api_key": "test-key"},
])
def test_model_request_rejects_invalid_input(changes):
    values = {"provider": "one", "model_name": "model", "max_tokens": 42}
    with pytest.raises(ValidationError) as error:
        ModelRequest(**(values | changes))
    assert "test-key" not in str(error.value)
