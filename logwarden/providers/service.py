from contextlib import asynccontextmanager
from uuid import UUID

from pydantic import SecretStr, ValidationError
from sqlalchemy.exc import IntegrityError

from logwarden.auth.audit import audit
from logwarden.providers.contracts import ProviderConfigurationError
from logwarden.providers.exceptions import InvalidProviderError, ProviderConflictError, ProviderNotFoundError
from logwarden.providers.models import ProviderConfiguration
from logwarden.providers.repository import ProviderRepository
from logwarden.providers.schemas import ProviderCreate, ProviderFilters, ProviderResponse, ProviderSettings, ProviderUpdate
from logwarden.providers.secrets import InvalidProviderKeyError, ProviderSecretService


class ProviderService:
    def __init__(self, repository: ProviderRepository, master_key: SecretStr | None, actor_id: UUID):
        self.repository = repository
        self.secrets = ProviderSecretService(repository, master_key)
        self.actor_id = actor_id

    @asynccontextmanager
    async def _write(self):
        try:
            async with self.repository.session.begin():
                yield
        except IntegrityError as exc:
            constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
            if constraint == "uq_provider_configurations_name":
                raise ProviderConflictError("Provider name already exists") from None
            if constraint == "uq_provider_configurations_default":
                raise ProviderConflictError("This provider type already has a default connection") from None
            raise
        except ProviderConfigurationError as exc:
            raise ProviderConflictError(str(exc)) from None
        except (InvalidProviderKeyError, ValidationError):
            raise InvalidProviderError() from None

    async def _get(self, provider_id: UUID, *, lock: bool = False) -> ProviderConfiguration:
        connection = await self.repository.get(provider_id, lock=lock)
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
