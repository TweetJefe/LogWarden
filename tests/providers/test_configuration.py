import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy import insert
from sqlalchemy.exc import IntegrityError

from logwarden.integrations.openai_compatible import OpenAICompatibleAdapter
from logwarden.investigations.exceptions import ReportGenerationError
from logwarden.providers.configuration import ProviderType
from logwarden.providers.models import ProviderConfiguration
from logwarden.providers.repository import ProviderRepository
from logwarden.providers.schemas import ProviderSettings
from logwarden.workers.providers import resolve_provider

pytestmark = pytest.mark.anyio
GATEWAY = "https://gateway.invalid/team/v1"


@pytest.fixture
async def repository(session):
    async with session.begin():
        connection = await session.connection()
        await connection.run_sync(ProviderConfiguration.__table__.create)
    return ProviderRepository(session)


def resolve(session, name):
    return resolve_provider(
        session, name, openrouter_api_key=SecretStr("router-key"), ollama_base_url="http://local:11434/v1",
        openai_compatible=OpenAICompatibleAdapter(GATEWAY, SecretStr("gateway-key"), "tool"),
    )


@pytest.mark.parametrize("changes", [
    {"name": "  "}, {"provider_type": "local"}, {"api_key": "private-key"},
    {"provider_type": "openrouter", "base_url": GATEWAY},
    {"provider_type": "ollama"}, {"provider_type": "openai-compatible"},
    {"provider_type": "ollama", "base_url": "http://host/api"},
    {"provider_type": "ollama", "base_url": "http://host", "output_mode": "tool"},
    {"provider_type": "openai-compatible", "base_url": GATEWAY, "output_mode": "invalid"},
    {"provider_type": "openai-compatible", "base_url": GATEWAY + "?key=private-key"},
    {"provider_type": "openai-compatible", "base_url": "https://user:private-key@host/v1"},
])
def test_configuration_rejects_secrets_and_incompatible_options(changes):
    values = {"provider_type": "openrouter", "name": "Test"} | changes
    with pytest.raises(ValidationError) as error:
        ProviderSettings.model_validate(values)
    assert "private-key" not in str(error.value)


async def test_named_connections_round_trip_and_default_selection(repository, session):
    async with session.begin():
        first = await repository.create(ProviderSettings(
            name="  Alpha  ", provider_type="ollama", base_url="http://gpu:11434", is_default=True,
        ))
        second = await repository.create(ProviderSettings(
            name="Beta", provider_type="ollama", base_url="http://other:11434/",
        ))
        third = await repository.create(ProviderSettings(
            name="Gateway", provider_type="openai-compatible", base_url=GATEWAY + "/", is_default=True,
        ))
        assert first.id.version == 7 and first.created_at and first.updated_at
        assert third.output_mode == "native" and third.base_url == GATEWAY
        first_id, second_id = first.id, second.id
    session.expunge_all()
    async with session.begin():
        assert [row.name for row in await repository.list_providers()] == ["Alpha", "Beta", "Gateway"]
        selected = await repository.get_default(ProviderType.OLLAMA)
        assert selected.id == first_id and selected.base_url == "http://gpu:11434/v1"
        assert await repository.get_default(ProviderType.OPENROUTER) is None
        await repository.update(selected, ProviderSettings(
            name="Alpha", provider_type="ollama", base_url=selected.base_url,
        ))
        other = await repository.get(second_id, lock=True)
        await repository.update(other, ProviderSettings(
            name=other.name, provider_type=other.provider_type, base_url=other.base_url, is_default=True,
        ))
    assert (await resolve(session, "Ollama")).base_url == "http://other:11434/v1"
    assert not session.in_transaction()


@pytest.mark.parametrize("changes", [
    {"name": "PRIMARY", "is_default": False},
    {"name": "Other", "is_default": True, "is_enabled": False},
    {"name": "Other", "provider_type": "local"},
    {"name": "Other", "provider_type": "openrouter", "base_url": GATEWAY},
    {"name": "Other", "provider_type": "ollama", "base_url": None},
    {"name": "Other", "provider_type": "ollama", "base_url": "http://user:pass@host"},
    {"name": "Other", "provider_type": "ollama", "base_url": "http://host/v1?key=test"},
    {"name": "Other", "provider_type": "openai-compatible", "base_url": GATEWAY, "output_mode": "bad"},
])
async def test_postgres_constraints_protect_direct_writes(repository, session, changes):
    async with session.begin():
        await repository.create(ProviderSettings(name="Primary", provider_type="openrouter", is_default=True))
    with pytest.raises(IntegrityError):
        async with session.begin():
            await session.execute(insert(ProviderConfiguration).values({"provider_type": "openrouter"} | changes))


async def test_overrides_are_reloaded_without_moving_credentials(repository, session):
    adapter = await resolve(session, "openai-compatible")
    assert adapter.base_url == GATEWAY and adapter.output_mode == "tool"
    async with session.begin():
        row = await repository.create(ProviderSettings(
            name="Gateway", provider_type="openai-compatible", base_url=GATEWAY, is_default=True,
        ))
    adapter = await resolve(session, "openai_compatible")
    assert adapter.output_mode == "native" and adapter.api_key == SecretStr("gateway-key")
    async with session.begin():
        await repository.update(row, ProviderSettings(
            name="Gateway", provider_type="openai-compatible", base_url="https://another.invalid/v1",
            is_default=True, output_mode="prompted",
        ))
    updated = await resolve(session, "OPENAI-COMPATIBLE")
    assert updated.api_key is None and updated.output_mode == "prompted"
    assert adapter.base_url == GATEWAY and adapter.api_key == SecretStr("gateway-key")
    assert (await resolve(session, "OpenRouter")).api_key == SecretStr("router-key")
    assert await resolve(session, "local") is None


async def test_disabled_default_does_not_restore_environment_configuration(repository, session):
    async with session.begin():
        await repository.create(ProviderSettings(
            name="Cloud", provider_type="openrouter", is_enabled=False, is_default=True,
        ))
    with pytest.raises(ReportGenerationError, match="disabled"):
        await resolve(session, "openrouter")
    assert not session.in_transaction()


async def test_invalid_stored_endpoint_fails_without_exposing_address(repository, session):
    async with session.begin():
        session.add(ProviderConfiguration(
            name="Broken", provider_type="ollama", base_url="http://private-host/invalid", is_default=True,
        ))
    with pytest.raises(ReportGenerationError, match="Invalid configuration") as error:
        await resolve(session, "ollama")
    assert "private-host" not in str(error.value) and not session.in_transaction()
