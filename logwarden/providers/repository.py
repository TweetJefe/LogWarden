from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from logwarden.providers.configuration import ProviderType
from logwarden.providers.models import ProviderConfiguration
from logwarden.providers.schemas import ProviderSettings


class ProviderRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get(self, provider_id: UUID, *, lock: bool = False) -> ProviderConfiguration | None:
        return await self.session.get(ProviderConfiguration, provider_id, with_for_update=lock, populate_existing=True)

    async def get_default(self, provider_type: ProviderType) -> ProviderConfiguration | None:
        statement = select(ProviderConfiguration).where(
            ProviderConfiguration.provider_type == provider_type, ProviderConfiguration.is_default,
        ).execution_options(populate_existing=True)
        return await self.session.scalar(statement)

    async def list_providers(self) -> list[ProviderConfiguration]:
        statement = select(ProviderConfiguration).order_by(ProviderConfiguration.name)
        return list(await self.session.scalars(statement))

    async def create(self, settings: ProviderSettings) -> ProviderConfiguration:
        connection = ProviderConfiguration(**settings.model_dump())
        self.session.add(connection)
        await self.session.flush()
        return connection

    async def update(self, connection: ProviderConfiguration, settings: ProviderSettings) -> ProviderConfiguration:
        for name, value in settings.model_dump().items():
            setattr(connection, name, value)
        await self.session.flush()
        await self.session.refresh(connection)
        return connection
