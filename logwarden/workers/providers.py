from dataclasses import replace

from pydantic import SecretStr, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from logwarden.core.config import DEFAULT_AGENT_OUTPUT_TOKENS, DEFAULT_AGENT_TIMEOUT_SECONDS
from logwarden.integrations.ollama import OllamaAdapter
from logwarden.integrations.openai_compatible import OpenAICompatibleAdapter
from logwarden.integrations.openrouter import OpenRouterAdapter
from logwarden.investigations.agents.runtime import AgentModel
from logwarden.investigations.exceptions import ReportGenerationError
from logwarden.investigations.metrics import Stage
from logwarden.model_profiles.repository import ProfileRepository
from logwarden.model_profiles.schemas import ProfileSnapshot
from logwarden.providers.budgets import ConnectionLimits
from logwarden.providers.configuration import ProviderType
from logwarden.providers.contracts import ModelProvider
from logwarden.providers.factory import ModelFactory
from logwarden.providers.privacy import ExternalProviderBlocked, ProviderPrivacy
from logwarden.providers.repository import ProviderRepository
from logwarden.providers.schemas import ProviderSettings
from logwarden.providers.secrets import ProviderKeys, ProviderSecretError


class InactiveProfileError(ReportGenerationError):
    pass


async def resolve_provider(
    session: AsyncSession, provider: str, *, openrouter_api_key: SecretStr | None,
    ollama_base_url: str, openai_compatible: OpenAICompatibleAdapter | None,
    provider_encryption_key: SecretStr | None = None, profile: ProfileSnapshot | None = None,
    privacy: ProviderPrivacy = ProviderPrivacy(),
) -> ModelProvider | None:
    adapter, _ = await _resolve_connection(
        session, provider, openrouter_api_key=openrouter_api_key, ollama_base_url=ollama_base_url,
        openai_compatible=openai_compatible, provider_encryption_key=provider_encryption_key, profile=profile, privacy=privacy,
    )
    return adapter


async def _resolve_connection(
    session: AsyncSession, provider: str, *, openrouter_api_key: SecretStr | None,
    ollama_base_url: str, openai_compatible: OpenAICompatibleAdapter | None,
    provider_encryption_key: SecretStr | None = None, profile: ProfileSnapshot | None = None,
    privacy: ProviderPrivacy = ProviderPrivacy(),
) -> tuple[ModelProvider | None, ConnectionLimits | None]:
    try:
        kind = ProviderType(provider.casefold().replace("_", "-"))
    except ValueError:
        return None, None

    fallback = openai_compatible or OpenAICompatibleAdapter()
    default_url = ollama_base_url if kind == ProviderType.OLLAMA else fallback.base_url
    keys = ProviderKeys(provider_encryption_key, openrouter_api_key, fallback.base_url, fallback.api_key)
    api_key = None
    limits = None
    async with session.begin():
        if profile is not None:
            connection = await ProfileRepository(session).active_provider(profile, include_secret=True)
            if connection is None or profile.provider_type != kind:
                raise InactiveProfileError("Model profile or provider is no longer available")
        else:
            connection = await ProviderRepository(session).get_default(kind, include_secret=True)
        if connection is not None and not connection.is_enabled:
            raise ReportGenerationError(f"Provider {kind.value} is disabled")
        try:
            settings = ProviderSettings.model_validate(connection) if connection is not None else None
            url = privacy.endpoint(kind, settings.base_url if settings else default_url)
            if connection is not None and settings is not None:
                api_key = keys.resolve(connection, settings)
                limits = ConnectionLimits.model_validate(connection)
        except ProviderSecretError as exc:
            raise ReportGenerationError(str(exc)) from None
        except ValidationError:
            raise ReportGenerationError(f"Invalid configuration for provider {kind.value}") from None

    if kind == ProviderType.OPENROUTER:
        return OpenRouterAdapter(api_key=api_key if settings is not None else openrouter_api_key), limits
    if kind == ProviderType.OLLAMA:
        return OllamaAdapter(base_url=url or ollama_base_url, api_key=api_key), limits

    if settings is None:
        return replace(fallback, base_url=url), None
    return OpenAICompatibleAdapter(
        base_url=url,
        api_key=api_key,
        output_mode=settings.output_mode or "native",
    ), limits


async def resolve_agent_models(
    session: AsyncSession, *, stages: tuple[Stage, ...], provider: str, model_name: str,
    model_profile: dict | None, agent_profiles: dict | None,
    openrouter_api_key: SecretStr | None, ollama_base_url: str,
    openai_compatible: OpenAICompatibleAdapter | None, provider_encryption_key: SecretStr | None,
    agent_timeout_seconds: int = DEFAULT_AGENT_TIMEOUT_SECONDS,
    agent_default_output_tokens: int = DEFAULT_AGENT_OUTPUT_TOKENS,
    fallback_profiles: list[dict] | None = None, privacy: ProviderPrivacy = ProviderPrivacy(),
) -> tuple[dict[Stage, AgentModel], tuple[AgentModel, ...]]:
    resolved: dict[ProfileSnapshot | None, AgentModel] = {}

    async def resolve(profile: ProfileSnapshot | None) -> AgentModel | None:
        if profile in resolved:
            return resolved[profile]
        privacy.check_model(profile.provider_type if profile else provider, profile.model_name if profile else model_name)
        adapter, connection = await _resolve_connection(
            session, profile.provider_type if profile else provider,
            openrouter_api_key=openrouter_api_key, ollama_base_url=ollama_base_url,
            openai_compatible=openai_compatible, provider_encryption_key=provider_encryption_key, profile=profile, privacy=privacy,
        )
        if adapter is None:
            return None
        resolved[profile] = AgentModel(
            factory=ModelFactory([adapter]), provider=adapter.name, connection=connection, privacy=privacy,
            model_name=profile.model_name if profile else model_name,
            trust_env=adapter.name.casefold() == ProviderType.OPENROUTER,
            free_fallback_models=profile.free_fallback_models if profile else (),
            temperature=profile.temperature if profile else None,
            timeout_seconds=(profile.timeout_seconds if profile else None) or agent_timeout_seconds,
            max_output_tokens=(profile.max_output_tokens if profile else None) or agent_default_output_tokens,
        )
        return resolved[profile]

    models = {}
    for stage in stages:
        selected = (agent_profiles or {}).get(stage, model_profile)
        model = await resolve(ProfileSnapshot.model_validate(selected) if selected is not None else None)
        if model is None:
            if agent_profiles or fallback_profiles:
                raise ReportGenerationError("Agent profiles require an LLM provider")
            return {}, ()
        models[stage] = model

    fallbacks = []
    for item in fallback_profiles or ():
        try:
            model = await resolve(ProfileSnapshot.model_validate(item))
        except (InactiveProfileError, ExternalProviderBlocked):
            continue
        if model is not None:
            fallbacks.append(model)
    return models, tuple(fallbacks)
