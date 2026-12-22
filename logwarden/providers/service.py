from contextlib import asynccontextmanager
from uuid import UUID

from pydantic import SecretStr, ValidationError
from sqlalchemy.exc import IntegrityError

from logwarden.auth.audit import audit
from logwarden.providers.contracts import ProviderConfigurationError
from logwarden.providers.discovery import discover_models
from logwarden.providers.exceptions import InvalidProviderError, ProviderConflictError, ProviderNotFoundError
from logwarden.providers.models import ProviderConfiguration
from logwarden.providers.privacy import ProviderPrivacy
from logwarden.providers.probe import check_connection
from logwarden.providers.repository import ProviderRepository
from logwarden.providers.schemas import (
    ProviderCheckResponse,
    ProviderCreate,
    ProviderFilters,
    ProviderModelsResponse,
    ProviderResponse,
    ProviderSettings,
    ProviderUpdate,
)
from logwarden.providers.secrets import InvalidProviderKeyError, ProviderKeys, ProviderSecretService


class ProviderService:
    def __init__(
        self, repository: ProviderRepository, keys: ProviderKeys, actor_id: UUID,
        privacy: ProviderPrivacy = ProviderPrivacy(),
    ):
        self.privacy = privacy
        self.repository = repository
        self.keys = keys
        self.secrets = ProviderSecretService(repository, keys.master_key)
        self.actor_id = actor_id

    @asynccontextmanager
    async def _write(self):
        try:
            async with self.repository.session.begin():
                yield
        except IntegrityError as exc:
            constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
            if constraint == "fk_model_profiles_provider":
                raise ProviderConflictError("Provider connection is used by a model profile") from None
            if constraint == "uq_provider_configurations_name":
                raise ProviderConflictError("Provider name already exists") from None
            if constraint == "uq_provider_configurations_default":
                raise ProviderConflictError("This provider type already has a default connection") from None
            raise
        except ProviderConfigurationError as exc:
            raise ProviderConflictError(str(exc)) from None
        except (InvalidProviderKeyError, ValidationError):
            raise InvalidProviderError() from None

    async def _get(
        self, provider_id: UUID, *, lock: bool = False, include_secret: bool = False,
    ) -> ProviderConfiguration:
        connection = await self.repository.get(provider_id, lock=lock, include_secret=include_secret)
        if connection is None:
            raise ProviderNotFoundError()
        return connection

    async def create(self, data: ProviderCreate) -> ProviderResponse:
        async with self._write():
            connection = await self.repository.create(ProviderSettings.model_validate(data.model_dump()))
            if data.api_key is not None:
                await self.secrets.set_api_key(connection.id, data.api_key)
            result = ProviderResponse.model_validate(connection)
        audit("provider.created", user_id=self.actor_id, provider_id=result.id)
        return result

    async def get(self, provider_id: UUID) -> ProviderResponse:
        async with self.repository.session.begin():
            return ProviderResponse.model_validate(await self._get(provider_id))

    async def _connection_settings(self, provider_id: UUID) -> tuple[ProviderSettings, SecretStr | None]:
        async with self.repository.session.begin():
            connection = await self._get(provider_id, include_secret=True)
            config = ProviderSettings.model_validate(connection)
            url = self.privacy.endpoint(config.provider_type, config.base_url)
            key = self.keys.resolve(connection, config) if config.is_enabled else None
            if url != config.base_url:
                config = config.model_copy(update={"base_url": url})
        return config, key

    async def list_models(self, provider_id: UUID) -> ProviderModelsResponse:
        config, key = await self._connection_settings(provider_id)
        result = await discover_models(config, key)
        audit("provider.models.listed", user_id=self.actor_id, provider_id=provider_id)
        return result

    async def test_connection(self, provider_id: UUID) -> ProviderCheckResponse:
        config, key = await self._connection_settings(provider_id)
        result = await check_connection(config, key)
        audit("provider.tested", user_id=self.actor_id, provider_id=provider_id)
        return result

    async def list_providers(self, filters: ProviderFilters) -> list[ProviderResponse]:
        async with self.repository.session.begin():
            rows = await self.repository.list_providers(filters)
            return [ProviderResponse.model_validate(row) for row in rows]

    async def update(self, provider_id: UUID, data: ProviderUpdate) -> ProviderResponse:
        async with self._write():
            connection = await self._get(provider_id, lock=True)
            current = ProviderSettings.model_validate(connection)
            updated = data.apply_to(current)
            if data.is_default is True and (not current.is_default or updated.provider_type != current.provider_type):
                await self.repository.unset_other_default(updated.provider_type, provider_id)
            if "api_key" in data.model_fields_set and connection.has_api_key:
                await self.secrets.clear_api_key(provider_id)
            if current != updated:
                await self.repository.update(connection, updated)
            if data.api_key is not None:
                await self.secrets.set_api_key(provider_id, data.api_key)
            result = ProviderResponse.model_validate(connection)
        audit("provider.updated", user_id=self.actor_id, provider_id=provider_id)
        return result

    async def delete(self, provider_id: UUID) -> None:
        async with self._write():
            await self.repository.delete(await self._get(provider_id, lock=True))
        audit("provider.deleted", user_id=self.actor_id, provider_id=provider_id)
