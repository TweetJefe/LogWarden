from pydantic import SecretStr, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from logwarden.integrations.ollama import OllamaAdapter
from logwarden.integrations.openai_compatible import OpenAICompatibleAdapter
from logwarden.integrations.openrouter import OpenRouterAdapter
from logwarden.investigations.exceptions import ReportGenerationError
from logwarden.providers.configuration import ProviderType
from logwarden.providers.contracts import ModelProvider
from logwarden.providers.repository import ProviderRepository
from logwarden.providers.schemas import ProviderSettings
from logwarden.providers.secrets import ProviderSecretError, decrypt_api_key


async def resolve_provider(
    session: AsyncSession, provider: str, *, openrouter_api_key: SecretStr | None,
    ollama_base_url: str, openai_compatible: OpenAICompatibleAdapter | None,
    provider_encryption_key: SecretStr | None = None,
) -> ModelProvider | None:
    try:
        kind = ProviderType(provider.casefold().replace("_", "-"))
    except ValueError:
        return None

    stored_key = None
    async with session.begin():
        connection = await ProviderRepository(session).get_default(kind, include_secret=True)
        if connection is not None and not connection.is_enabled:
            raise ReportGenerationError(f"Provider {kind.value} is disabled")
        try:
            settings = ProviderSettings.model_validate(connection) if connection is not None else None
            if connection is not None and settings is not None and connection.encrypted_api_key is not None:
                stored_key = decrypt_api_key(
                    provider_encryption_key, connection.id, settings, connection.encrypted_api_key,
                )
        except ProviderSecretError as exc:
            raise ReportGenerationError(str(exc)) from None
        except ValidationError:
            raise ReportGenerationError(f"Invalid configuration for provider {kind.value}") from None

    if kind == ProviderType.OPENROUTER:
        return OpenRouterAdapter(api_key=stored_key or openrouter_api_key)
    if kind == ProviderType.OLLAMA:
        return OllamaAdapter(
            base_url=settings.base_url if settings and settings.base_url else ollama_base_url, api_key=stored_key,
        )

    fallback = openai_compatible or OpenAICompatibleAdapter()
    if settings is None:
        return fallback
    return OpenAICompatibleAdapter(
        base_url=settings.base_url,
        api_key=stored_key or (fallback.api_key if settings.base_url == fallback.base_url else None),
        output_mode=settings.output_mode or "native",
    )
