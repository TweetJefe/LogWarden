from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from logwarden.model_profiles.models import ModelProfile
from logwarden.model_profiles.schemas import ProfileFilters, ProfileSnapshot
from logwarden.providers.models import ProviderConfiguration


class ProfileRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get(self, profile_id: UUID, *, lock: bool = False) -> ModelProfile | None:
        statement = select(ModelProfile).where(ModelProfile.id == profile_id).execution_options(populate_existing=True)
        if lock:
            statement = statement.with_for_update(of=ModelProfile)
        return await self.session.scalar(statement)

    async def active_provider(
        self, snapshot: ProfileSnapshot, *, include_secret: bool = False,
    ) -> ProviderConfiguration | None:
        statement = (
            select(ProviderConfiguration)
            .join(ModelProfile, ModelProfile.provider_id == ProviderConfiguration.id)
            .where(
                ModelProfile.id == snapshot.id, ModelProfile.is_enabled,
                ProviderConfiguration.id == snapshot.provider_id, ProviderConfiguration.is_enabled,
                ProviderConfiguration.provider_type == snapshot.provider_type,
                ProviderConfiguration.base_url == snapshot.base_url,
                ProviderConfiguration.output_mode == snapshot.output_mode,
            )
            .execution_options(populate_existing=True)
        )
        if include_secret:
            statement = statement.options(undefer(ProviderConfiguration.encrypted_api_key))
        return await self.session.scalar(statement)

    async def list_profiles(self, filters: ProfileFilters) -> list[ModelProfile]:
        statement = select(ModelProfile).order_by(ModelProfile.name, ModelProfile.id)
        if filters.provider_id is not None:
            statement = statement.where(ModelProfile.provider_id == filters.provider_id)
        if filters.is_enabled is not None:
            statement = statement.where(ModelProfile.is_enabled == filters.is_enabled)
        return list(await self.session.scalars(statement.limit(filters.limit).offset(filters.offset)))

    async def save(self, profile: ModelProfile) -> ModelProfile:
        self.session.add(profile)
        await self.session.flush()
        saved = await self.get(profile.id)
        if saved is None:
            raise RuntimeError("Saved profile is unavailable")
        return saved

    async def delete(self, profile: ModelProfile) -> None:
        await self.session.delete(profile)
        await self.session.flush()
