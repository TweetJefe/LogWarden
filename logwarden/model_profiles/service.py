from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy.exc import IntegrityError

from logwarden.auth.audit import audit
from logwarden.model_profiles.exceptions import ProfileConflictError, ProfileNotFoundError
from logwarden.model_profiles.models import ModelProfile
from logwarden.model_profiles.repository import ProfileRepository
from logwarden.model_profiles.schemas import (
    ProfileCreate, ProfileFilters, ProfileResponse, ProfileSnapshot, ProfileUpdate, supports_free_fallbacks,
)
from logwarden.providers.configuration import ProviderType, is_local_ollama_model
from logwarden.providers.exceptions import ProviderNotFoundError


def validate_model(profile: ModelProfile) -> None:
    if not supports_free_fallbacks(profile.provider.provider_type, profile.model_name, profile.free_fallback_models):
        raise ProfileConflictError("Free fallbacks require a distinct free OpenRouter primary model")
    if profile.provider.provider_type == ProviderType.OLLAMA and not is_local_ollama_model(profile.model_name):
        raise ProfileConflictError("Choose a local Ollama model")


async def snapshot_profile(repository: ProfileRepository, profile_id: UUID) -> ProfileSnapshot:
    profile = await repository.get(profile_id)
    if profile is None:
        raise ProfileNotFoundError()
    if not profile.is_enabled or not profile.provider.is_enabled:
        raise ProfileConflictError("Model profile or provider is disabled")
    validate_model(profile)
    return ProfileSnapshot.model_validate(profile)


class ProfileService:
    def __init__(self, repository: ProfileRepository, actor_id: UUID):
        self.repository = repository
        self.actor_id = actor_id

    @asynccontextmanager
    async def _write(self):
        try:
            async with self.repository.session.begin():
                yield
        except IntegrityError as exc:
            constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
            if constraint == "uq_model_profiles_name":
                raise ProfileConflictError("Model profile name already exists") from None
            if constraint == "fk_services_auto_profile":
                raise ProfileConflictError("This profile is assigned to a monitored service") from None
            if constraint == "fk_model_profiles_provider":
                raise ProviderNotFoundError() from None
            raise

    async def _get(self, profile_id: UUID, *, lock: bool = False) -> ModelProfile:
        profile = await self.repository.get(profile_id, lock=lock)
        if profile is None:
            raise ProfileNotFoundError()
        return profile

    async def create(self, data: ProfileCreate) -> ProfileResponse:
        async with self._write():
            profile = await self.repository.save(ModelProfile(**data.model_dump()))
            validate_model(profile)
            result = ProfileResponse.model_validate(profile)
        audit("model_profile.created", user_id=self.actor_id, profile_id=result.id)
        return result

    async def get(self, profile_id: UUID) -> ProfileResponse:
        async with self.repository.session.begin():
            return ProfileResponse.model_validate(await self._get(profile_id))

    async def list_profiles(self, filters: ProfileFilters) -> list[ProfileResponse]:
        async with self.repository.session.begin():
            profiles = await self.repository.list_profiles(filters)
            return [ProfileResponse.model_validate(profile) for profile in profiles]

    async def update(self, profile_id: UUID, data: ProfileUpdate) -> ProfileResponse:
        async with self._write():
            profile = await self._get(profile_id, lock=True)
            for name, value in data.model_dump(exclude_unset=True).items():
                setattr(profile, name, value)
            profile = await self.repository.save(profile)
            validate_model(profile)
            result = ProfileResponse.model_validate(profile)
        audit("model_profile.updated", user_id=self.actor_id, profile_id=profile_id)
        return result

    async def delete(self, profile_id: UUID) -> None:
        async with self._write():
            await self.repository.delete(await self._get(profile_id, lock=True))
        audit("model_profile.deleted", user_id=self.actor_id, profile_id=profile_id)
