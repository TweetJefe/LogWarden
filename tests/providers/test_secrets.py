import base64
import os
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import inspect, select, update

from logwarden.core.config import Settings
from logwarden.integrations.openai_compatible import OpenAICompatibleAdapter
from logwarden.investigations.agents.runtime import AgentModel, run_agent
from logwarden.investigations.exceptions import ReportGenerationError
from logwarden.providers.contracts import ProviderConfigurationError
from logwarden.providers.factory import ModelFactory
from logwarden.providers.models import ProviderConfiguration
from logwarden.providers.schemas import ProviderSettings
from logwarden.providers.secrets import ProviderSecretError, ProviderSecretService, decrypt_api_key, encrypt_api_key
from logwarden.workers.providers import resolve_provider
from tests.agents.provider import SPEC, Analysis, completion

pytestmark = pytest.mark.anyio
TOKEN = SecretStr("private-test-token")
URL = "https://gateway.invalid/team/v1"
CONFIG = ProviderSettings(name="Team", provider_type="openai-compatible", base_url=URL, is_default=True)


def master_key():
    return SecretStr(base64.urlsafe_b64encode(os.urandom(32)).decode("ascii"))


def resolve(session, key, name="openai-compatible"):
    return resolve_provider(
        session, name, provider_encryption_key=key,
        ollama_base_url="http://local:11434/v1", openrouter_api_key=SecretStr("env-router"),
        openai_compatible=OpenAICompatibleAdapter(URL, SecretStr("env-compatible")),
    )


def test_master_secret_not_exported():
    key = master_key()
    settings = Settings(_env_file=None, database_url="unused", provider_encryption_key=key)
    assert "provider_encryption_key" not in settings.model_dump()
    assert key.get_secret_value() not in repr(settings)


def test_read_existing_provider_ciphertext_after_shared_storage_extraction():
    key = SecretStr(base64.urlsafe_b64encode(bytes(range(32))).decode("ascii"))
    encrypted = bytes.fromhex("0143f5bb50b1009177aff73346a54eb46ae48643382872613af5271c5f392971a097044c361ef815")
    assert decrypt_api_key(key, UUID(int=1), CONFIG, encrypted) == SecretStr("compat-test")


def test_ciphertext_is_fresh_and_bound_to_the_connection():
    key, provider_id = master_key(), uuid4()
    encrypted = encrypt_api_key(key, provider_id, CONFIG, TOKEN)
    assert TOKEN.get_secret_value().encode() not in encrypted
    assert encrypted != encrypt_api_key(key, provider_id, CONFIG, TOKEN)
    assert decrypt_api_key(key, provider_id, CONFIG, encrypted) == TOKEN
    for other_id, other_config in [
        (uuid4(), CONFIG),
        (provider_id, CONFIG.model_copy(update={"base_url": URL + "/different"})),
        (provider_id, ProviderSettings(name="Other", provider_type="ollama", base_url="http://local:11434")),
    ]:
        with pytest.raises(ProviderSecretError):
            decrypt_api_key(key, other_id, other_config, encrypted)
    for invalid in [b"", encrypted[:-1], b"\x02" + encrypted[1:], encrypted[:-1] + bytes([encrypted[-1] ^ 1])]:
        with pytest.raises(ProviderSecretError):
            decrypt_api_key(key, provider_id, CONFIG, invalid)


@pytest.mark.parametrize("value", [None, "", "invalid-private-value", "YQ==", "x" * 64])
def test_reject_invalid_master_keys(value):
    key = SecretStr(value) if value is not None else None
    with pytest.raises(ProviderSecretError, match="PROVIDER_ENCRYPTION_KEY") as error:
        encrypt_api_key(key, uuid4(), CONFIG, TOKEN)
    assert TOKEN.get_secret_value() not in str(error.value)
    if value:
        assert value not in str(error.value)


@pytest.mark.parametrize("value", ["", "  ", "first\nsecond", "x" * 4097])
def test_reject_unusable_api_keys(value):
    with pytest.raises(ProviderSecretError):
        encrypt_api_key(master_key(), uuid4(), CONFIG, SecretStr(value))


@pytest.mark.parametrize("kind, url, model", [
    ("openrouter", None, "openai/gpt-4o-mini"),
    ("ollama", "http://local:11434", "qwen2.5:7b"),
    ("openai-compatible", URL, "team-model"),
])
async def test_stored_key_reaches_only_the_provider_header(repository, session, monkeypatch, kind, url, model):
    key = master_key()
    service = ProviderSecretService(repository, key)
    async with session.begin():
        connection = await repository.create(ProviderSettings(
            name="Team", provider_type=kind, base_url=url, is_default=True,
        ))
        assert not connection.has_api_key
        await service.set_api_key(connection.id, TOKEN)
        assert connection.has_api_key
    session.expunge_all()
    async with session.begin():
        stored, = await repository.list_providers()
        assert "encrypted_api_key" in inspect(stored).unloaded
        assert stored.has_api_key
        assert "api_key" not in ProviderSettings.model_validate(stored).model_dump_json()
        blob = await session.scalar(select(ProviderConfiguration.encrypted_api_key))
        assert TOKEN.get_secret_value().encode() not in blob and key.get_secret_value().encode() not in blob

    calls = []

    async def send(self, request):
        calls.append(request)
        if kind == "openrouter":
            return completion(request, {"summary": "done"})
        return httpx.Response(200, json={
            "id": "test", "object": "chat.completion", "created": 1720000000, "model": model,
            "choices": [{"index": 0, "finish_reason": "stop", "message": {
                "role": "assistant", "content": '{"summary":"done"}',
            }}],
        })

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    adapter = await resolve(session, key, kind)
    agent = AgentModel(factory=ModelFactory([adapter]), provider=adapter.name, model_name=model, trust_env=False)
    assert await run_agent(SPEC, "Analyze a timeout", model=agent) == Analysis(summary="done")
    request, = calls
    assert request.headers.get_list("authorization") == ["Bearer " + TOKEN.get_secret_value()]
    for secret in (key, TOKEN):
        assert secret.get_secret_value() not in request.content.decode() + str(request.url) + repr(adapter)


async def test_replace_clear_and_environment_fallback(repository, session):
    key = master_key()
    service = ProviderSecretService(repository, key)
    async with session.begin():
        row = await repository.create(CONFIG)
        await service.set_api_key(row.id, TOKEN)
        provider_id = row.id
    for invalid in (None, master_key(), SecretStr("broken")):
        with pytest.raises(ReportGenerationError):
            await resolve(session, invalid)
        assert not session.in_transaction()
    async with session.begin():
        await service.set_api_key(provider_id, SecretStr("replacement"))
    assert (await resolve(session, key)).api_key == SecretStr("replacement")
    async with session.begin():
        await service.clear_api_key(provider_id)
        assert not (await repository.get(provider_id)).has_api_key
    assert (await resolve(session, None)).api_key == SecretStr("env-compatible")
    async with session.begin():
        with pytest.raises(ProviderSecretError, match="not found"):
            await service.set_api_key(uuid4(), TOKEN)


async def test_keep_key_on_rename_and_reject_endpoint_change(repository, session):
    key = master_key()
    async with session.begin():
        row = await repository.create(CONFIG)
        await ProviderSecretService(repository, key).set_api_key(row.id, TOKEN)
        await repository.update(row, CONFIG.model_copy(update={"name": "Renamed", "output_mode": "tool"}))
    assert (await resolve(session, key)).api_key == TOKEN
    async with session.begin():
        with pytest.raises(ProviderConfigurationError):
            await repository.update(row, CONFIG.model_copy(update={"base_url": URL + "/other"}))
        await session.execute(update(ProviderConfiguration).values(base_url=URL + "/other"))
    with pytest.raises(ReportGenerationError, match="Cannot decrypt"):
        await resolve(session, key)
