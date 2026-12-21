from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from logwarden.providers.configuration import ProviderType
from logwarden.providers.contracts import ProviderConfigurationError
from logwarden.providers.models import ProviderConfiguration
from logwarden.providers.schemas import ProviderFilters, ProviderSettings


class ProviderRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get(
        self, provider_id: UUID, *, lock: bool = False, include_secret: bool = False,
    ) -> ProviderConfiguration | None:
        return await self.session.get(
            ProviderConfiguration, provider_id, with_for_update=lock, populate_existing=True,
            options=[undefer(ProviderConfiguration.encrypted_api_key)] if include_secret else [],
        )

    async def get_default(
        self, provider_type: ProviderType, *, include_secret: bool = False,
    ) -> ProviderConfiguration | None:
        statement = select(ProviderConfiguration).where(
            ProviderConfiguration.provider_type == provider_type, ProviderConfiguration.is_default,
        ).execution_options(populate_existing=True)
        if include_secret:
            statement = statement.options(undefer(ProviderConfiguration.encrypted_api_key))
        return await self.session.scalar(statement)

    async def list_providers(self, filters: ProviderFilters | None = None) -> list[ProviderConfiguration]:
        statement = select(ProviderConfiguration).order_by(ProviderConfiguration.name, ProviderConfiguration.id)
        if filters is not None:
            if filters.provider_type is not None:
                statement = statement.where(ProviderConfiguration.provider_type == filters.provider_type)
            if filters.is_enabled is not None:
                statement = statement.where(ProviderConfiguration.is_enabled == filters.is_enabled)
            statement = statement.limit(filters.limit).offset(filters.offset)
        return list(await self.session.scalars(statement))

    async def create(self, settings: ProviderSettings) -> ProviderConfiguration:
        connection = ProviderConfiguration(**settings.model_dump())
        self.session.add(connection)
        await self.session.flush()
        await self.session.refresh(connection)
        return connection

    async def store_encrypted_key(self, connection: ProviderConfiguration, encrypted: bytes | None) -> None:
        connection.encrypted_api_key = encrypted
        await self.session.flush()
        await self.session.refresh(connection)

    async def update(self, connection: ProviderConfiguration, settings: ProviderSettings) -> ProviderConfiguration:
        if connection.provider_type != settings.provider_type or connection.base_url != settings.base_url:
            await self.session.refresh(connection, ["has_api_key"], with_for_update=True)
            if connection.has_api_key:
                raise ProviderConfigurationError("Clear the stored API key before changing the provider or endpoint")
        for name, value in settings.model_dump().items():
            setattr(connection, name, value)
        await self.session.flush()
        await self.session.refresh(connection)
        return connection

    async def unset_other_default(self, provider_type: ProviderType, provider_id: UUID) -> None:
        await self.session.execute(
            update(ProviderConfiguration)
            .where(
                ProviderConfiguration.provider_type == provider_type,
                ProviderConfiguration.is_default,
                ProviderConfiguration.id != provider_id,
            )
            .values(is_default=False)
        )

    async def delete(self, connection: ProviderConfiguration) -> None:
        await self.session.delete(connection)
        await self.session.flush()
