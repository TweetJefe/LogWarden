import base64
import os
from dataclasses import dataclass
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import SecretStr, ValidationError

from logwarden.providers.configuration import ProviderType
from logwarden.providers.models import ProviderConfiguration
from logwarden.providers.repository import ProviderRepository
from logwarden.providers.schemas import ProviderSettings

VERSION = b"\x01"
NONCE_SIZE = 12


class ProviderSecretError(Exception):
    pass


class InvalidProviderKeyError(ProviderSecretError):
    pass


def _cipher(master_key: SecretStr | None) -> AESGCM:
    if not master_key:
        raise ProviderSecretError("Set PROVIDER_ENCRYPTION_KEY to use stored provider keys")
    try:
        key = base64.b64decode(master_key.get_secret_value(), altchars=b"-_", validate=True)
    except ValueError:
        raise ProviderSecretError("Invalid PROVIDER_ENCRYPTION_KEY") from None
    if len(key) != 32:
        raise ProviderSecretError("Invalid PROVIDER_ENCRYPTION_KEY")
    return AESGCM(key)


def _context(provider_id: UUID, settings: ProviderSettings) -> bytes:
    return b"\x00".join((
        b"logwarden.provider.api-key", VERSION, provider_id.bytes,
        settings.provider_type.value.encode(), (settings.base_url or "").encode(),
    ))


def encrypt_api_key(
    master_key: SecretStr | None, provider_id: UUID, settings: ProviderSettings, api_key: SecretStr,
) -> bytes:
    value = api_key.get_secret_value().strip()
    if not 1 <= len(value) <= 4096 or not value.isascii() or not value.isprintable():
        raise InvalidProviderKeyError("Invalid provider API key")
    nonce = os.urandom(NONCE_SIZE)
    payload = _cipher(master_key).encrypt(nonce, value.encode(), _context(provider_id, settings))
    return VERSION + nonce + payload


def decrypt_api_key(
    master_key: SecretStr | None, provider_id: UUID, settings: ProviderSettings, encrypted: bytes,
) -> SecretStr:
    if not encrypted.startswith(VERSION) or len(encrypted) < 30:
        raise ProviderSecretError("Invalid stored provider key")
    nonce = encrypted[1:1 + NONCE_SIZE]
    payload = encrypted[1 + NONCE_SIZE:]
    try:
        value = _cipher(master_key).decrypt(nonce, payload, _context(provider_id, settings))
        return SecretStr(value.decode("ascii"))
    except (InvalidTag, UnicodeDecodeError):
        raise ProviderSecretError("Cannot decrypt stored provider key") from None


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
