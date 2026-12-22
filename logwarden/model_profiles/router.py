from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from logwarden.auth.authorization import AUTHORIZATION_RESPONSES, require_permission
from logwarden.auth.permissions import Permission
from logwarden.model_profiles.dependencies import ProfileServiceDependency
from logwarden.model_profiles.schemas import ProfileCreate, ProfileFilters, ProfileResponse, ProfileUpdate

router = APIRouter(prefix="/model-profiles", tags=["model-profiles"], responses=AUTHORIZATION_RESPONSES)
READ = [Depends(require_permission(Permission.MODEL_PROFILE_READ))]
MANAGE = [Depends(require_permission(Permission.MODEL_PROFILE_MANAGE))]
NOT_FOUND = {404: {"description": "Profile or provider not found"}}
WRITE_ERRORS = NOT_FOUND | {409: {"description": "Duplicate name or incompatible model"}}


@router.post("", status_code=201, dependencies=MANAGE, responses=WRITE_ERRORS)
async def create_profile(data: ProfileCreate, service: ProfileServiceDependency) -> ProfileResponse:
    return await service.create(data)


@router.get("", dependencies=READ)
async def list_profiles(
    filters: Annotated[ProfileFilters, Query()], service: ProfileServiceDependency,
) -> list[ProfileResponse]:
    return await service.list_profiles(filters)


@router.get("/{profile_id}", dependencies=READ, responses=NOT_FOUND)
async def get_profile(profile_id: UUID, service: ProfileServiceDependency) -> ProfileResponse:
    return await service.get(profile_id)


@router.patch("/{profile_id}", dependencies=MANAGE, responses=WRITE_ERRORS)
async def update_profile(
    profile_id: UUID, data: ProfileUpdate, service: ProfileServiceDependency,
) -> ProfileResponse:
    return await service.update(profile_id, data)


@router.delete("/{profile_id}", status_code=204, dependencies=MANAGE, responses=NOT_FOUND)
async def delete_profile(profile_id: UUID, service: ProfileServiceDependency) -> None:
    await service.delete(profile_id)
