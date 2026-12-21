import httpx
import pytest
from pydantic import SecretStr

from logwarden.providers import discovery, probe
from logwarden.providers.discovery import discover_models
from logwarden.providers.schemas import ProviderSettings

pytestmark = pytest.mark.anyio
LOCAL = ProviderSettings(name="Ollama", provider_type="ollama", base_url="http://local:11434")
ROUTER = ProviderSettings(name="Cloud", provider_type="openrouter")
KEY = SecretStr("private-model-list-key")


@pytest.fixture
def catalog(monkeypatch):
    def install(payload, status=200):
        async def send(self, request):
            if isinstance(payload, Exception):
                raise payload
            return httpx.Response(status, json=payload)

        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)

    return install


async def test_normalize_sort_and_limit_metadata(catalog):
    catalog({"data": [
        {"id": "zeta:free", "name": "  Zeta ", "context_length": 8192, "description": "ignored"},
        {"id": "ABC", "name": None, "context_length": -1},
        {"id": "ABC", "name": "duplicate"},
        {"id": " abc ", "name": "\n", "context_length": True},
        {"id": "Acme/large", "name": "A" * 300, "context_length": "invalid"},
    ]})
    result = await discover_models(ROUTER, KEY)
    assert result.status == "ok"
    assert [model.model_dump() for model in result.models] == [
        {"id": "ABC", "name": "ABC", "context_length": None},
        {"id": "abc", "name": "abc", "context_length": None},
        {"id": "Acme/large", "name": "Acme/large", "context_length": None},
        {"id": "zeta:free", "name": "Zeta", "context_length": 8192},
    ]


async def test_local_catalog_excludes_models_rejected_by_worker(catalog):
    ids = ["qwen:7b", "team/model:latest", "a:CLOUD", "b-cloud", "https://url.invalid", "a\x00b", "x" * 201]
    catalog({"data": [{"id": value} for value in ids]})
    result = await discover_models(LOCAL, None)
    assert result.status == "ok" and [model.id for model in result.models] == ids[:2]


@pytest.mark.parametrize("data", [
    {}, None, [None], [{"name": "missing"}], [{"id": "  "}], [{"id": 123}], [{"id": "ok"}, {}],
])
async def test_reject_malformed_catalog(catalog, data):
    catalog({"data": data})
    result = await discover_models(ROUTER, KEY)
    assert result.status == "invalid_response" and result.models == []


@pytest.mark.parametrize("field", ["name", "id"])
async def test_reject_reflected_key(catalog, field):
    catalog({"data": [{"id": "safe"}, {"id": "second", field: "Bearer " + KEY.get_secret_value()}]})
    result = await discover_models(ROUTER, KEY)
    assert result.status == "invalid_response" and not result.models
    assert KEY.get_secret_value() not in result.model_dump_json()


async def test_empty_catalog_and_errors_are_distinct(catalog):
    catalog({"data": []})
    result = await discover_models(LOCAL, None)
    assert result.status == "ok" and result.models == []
    catalog({"error": KEY.get_secret_value()}, status=429)
    result = await discover_models(ROUTER, KEY)
    assert result.status == "rate_limited" and not result.models
    assert KEY.get_secret_value() not in result.model_dump_json()
    catalog(httpx.ReadTimeout("timeout"))
    assert (await discover_models(LOCAL, None)).status == "timeout"


async def test_oversized_catalog_is_rejected_without_truncating(catalog, monkeypatch):
    catalog({"data": [{"id": "one"}, {"id": "two"}]})
    monkeypatch.setattr(discovery, "MAX_CATALOG_ITEMS", 1)
    result = await discover_models(LOCAL, None)
    assert result.status == "invalid_response" and not result.models
    monkeypatch.setattr(discovery, "MAX_CATALOG_ITEMS", 2)
    monkeypatch.setattr(probe, "MAX_CATALOG_BYTES", 8)
    result = await discover_models(LOCAL, None)
    assert result.status == "invalid_response" and not result.models
