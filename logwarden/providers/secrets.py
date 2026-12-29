from dataclasses import dataclass
from uuid import UUID

from pydantic import SecretStr, ValidationError

from logwarden.core.secrets import SecretStorageError, decrypt_secret, encrypt_secret, secret_context
from logwarden.providers.configuration import ProviderType
from logwarden.providers.models import ProviderConfiguration
from logwarden.providers.repository import ProviderRepository
from logwarden.providers.schemas import ProviderSettings


class ProviderSecretError(Exception):
    pass


class InvalidProviderKeyError(ProviderSecretError):
    pass


def _context(provider_id: UUID, settings: ProviderSettings) -> bytes:
    return secret_context(b"logwarden.provider.api-key", provider_id, settings.provider_type, settings.base_url or "")


def encrypt_api_key(
    master_key: SecretStr | None, provider_id: UUID, settings: ProviderSettings, api_key: SecretStr,
) -> bytes:
    value = api_key.get_secret_value().strip()
    if not 1 <= len(value) <= 4096 or not value.isascii() or not value.isprintable():
        raise InvalidProviderKeyError("Invalid provider API key")
    try:
        return encrypt_secret(master_key, SecretStr(value), _context(provider_id, settings))
    except SecretStorageError as exc:
        raise ProviderSecretError(str(exc)) from None


def decrypt_api_key(
    master_key: SecretStr | None, provider_id: UUID, settings: ProviderSettings, encrypted: bytes,
) -> SecretStr:
    try:
        return decrypt_secret(master_key, encrypted, _context(provider_id, settings))
    except SecretStorageError as exc:
        raise ProviderSecretError(str(exc)) from None


@dataclass(frozen=True, slots=True, repr=False)
class ProviderKeys:
    master_key: SecretStr | None
    openrouter_api_key: SecretStr | None
    compatible_base_url: str | None
    compatible_api_key: SecretStr | None

    def resolve(self, connection: ProviderConfiguration, config: ProviderSettings) -> SecretStr | None:
        if connection.encrypted_api_key is not None:
            return decrypt_api_key(self.master_key, connection.id, config, connection.encrypted_api_key)
        if config.provider_type == ProviderType.OPENROUTER:
            return self.openrouter_api_key
        if config.provider_type == ProviderType.OPENAI_COMPATIBLE and config.base_url == self.compatible_base_url:
            return self.compatible_api_key
        return None


class ProviderSecretService:
    def __init__(self, repository: ProviderRepository, master_key: SecretStr | None):
        self.repository = repository
        self.master_key = master_key

    async def _locked(self, provider_id: UUID) -> ProviderConfiguration:
        connection = await self.repository.get(provider_id, lock=True)
        if connection is None:
            raise ProviderSecretError("Provider connection not found")
        return connection

    async def set_api_key(self, provider_id: UUID, api_key: SecretStr) -> None:
        connection = await self._locked(provider_id)
        try:
            settings = ProviderSettings.model_validate(connection)
        except ValidationError:
            raise ProviderSecretError("Invalid provider configuration") from None
        encrypted = encrypt_api_key(self.master_key, provider_id, settings, api_key)
        await self.repository.store_encrypted_key(connection, encrypted)

    async def clear_api_key(self, provider_id: UUID) -> None:
        connection = await self._locked(provider_id)
        await self.repository.store_encrypted_key(connection, None)
