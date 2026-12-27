from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query

from logwarden.auth.authorization import AUTHORIZATION_RESPONSES, require_permission
from logwarden.auth.permissions import Permission
from logwarden.model_profiles.dependencies import ProfileServiceDependency
from logwarden.model_profiles.schemas import ProfileCreate, ProfileFilters, ProfileResponse, ProfileUpdate

router = APIRouter(prefix="/model-profiles", tags=["model-profiles"], responses=AUTHORIZATION_RESPONSES)
READ = [Depends(require_permission(Permission.MODEL_PROFILE_READ))]
MANAGE = [Depends(require_permission(Permission.MODEL_PROFILE_MANAGE))]
NOT_FOUND = {404: {"description": "Profile or provider not found"}}
WRITE_ERRORS = NOT_FOUND | {409: {"description": "Duplicate name or incompatible model"}}


IncludeTimeout = Annotated[bool, Header(
    alias="X-LogWarden-Profile-Timeout", description="Include timeouts and free fallback models in v1 profile responses.",
)]
EXTENDED_FIELDS = {"timeout_seconds", "free_fallback_models"}


def profile_view(profile: ProfileResponse, include_timeout: bool) -> ProfileResponse:
    if include_timeout:
        return profile
    return ProfileResponse.model_validate(profile.model_dump(exclude=EXTENDED_FIELDS))


@router.post("", status_code=201, dependencies=MANAGE, responses=WRITE_ERRORS, response_model_exclude_unset=True)
async def create_profile(
    data: ProfileCreate, service: ProfileServiceDependency, include_timeout: IncludeTimeout = False,
) -> ProfileResponse:
    return profile_view(await service.create(data), include_timeout or not EXTENDED_FIELDS.isdisjoint(data.model_fields_set))


@router.get("", dependencies=READ, response_model_exclude_unset=True)
async def list_profiles(
    filters: Annotated[ProfileFilters, Query()], service: ProfileServiceDependency, include_timeout: IncludeTimeout = False,
) -> list[ProfileResponse]:
    return [profile_view(item, include_timeout) for item in await service.list_profiles(filters)]


@router.get("/{profile_id}", dependencies=READ, responses=NOT_FOUND, response_model_exclude_unset=True)
async def get_profile(
    profile_id: UUID, service: ProfileServiceDependency, include_timeout: IncludeTimeout = False,
) -> ProfileResponse:
    return profile_view(await service.get(profile_id), include_timeout)


@router.patch("/{profile_id}", dependencies=MANAGE, responses=WRITE_ERRORS, response_model_exclude_unset=True)
async def update_profile(
    profile_id: UUID, data: ProfileUpdate, service: ProfileServiceDependency, include_timeout: IncludeTimeout = False,
) -> ProfileResponse:
    updated = await service.update(profile_id, data)
    return profile_view(updated, include_timeout or not EXTENDED_FIELDS.isdisjoint(data.model_fields_set))


@router.delete("/{profile_id}", status_code=204, dependencies=MANAGE, responses=NOT_FOUND)
async def delete_profile(profile_id: UUID, service: ProfileServiceDependency) -> None:
    await service.delete(profile_id)
