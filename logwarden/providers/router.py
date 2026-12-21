from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, status

from logwarden.auth.authorization import AUTHORIZATION_RESPONSES
from logwarden.providers.dependencies import ProviderServiceDependency
from logwarden.providers.schemas import (
    ProviderCheckResponse,
    ProviderCreate,
    ProviderFilters,
    ProviderModelsResponse,
    ProviderResponse,
    ProviderUpdate,
)

router = APIRouter(prefix="/providers", tags=["providers"], responses=AUTHORIZATION_RESPONSES)

NOT_FOUND = {404: {"description": "Provider connection not found"}}
KEY_UNAVAILABLE = {503: {"description": "Provider key storage unavailable"}}
WRITE_ERRORS = KEY_UNAVAILABLE | {409: {"description": "Conflicting name, default connection or stored key"}}


@router.post("", status_code=status.HTTP_201_CREATED, responses=WRITE_ERRORS)
async def create_provider(data: ProviderCreate, service: ProviderServiceDependency) -> ProviderResponse:
    return await service.create(data)


@router.get("")
async def list_providers(
    filters: Annotated[ProviderFilters, Query()], service: ProviderServiceDependency,
) -> list[ProviderResponse]:
    return await service.list_providers(filters)


@router.get("/{provider_id}", responses=NOT_FOUND)
async def get_provider(provider_id: UUID, service: ProviderServiceDependency) -> ProviderResponse:
    return await service.get(provider_id)


@router.get(
    "/{provider_id}/models",
    responses=NOT_FOUND | KEY_UNAVAILABLE,
    description="List models from this saved connection without generating text. Check status before using models.",
)
async def list_provider_models(provider_id: UUID, service: ProviderServiceDependency) -> ProviderModelsResponse:
    return await service.list_models(provider_id)


@router.post(
    "/{provider_id}/test",
    responses=NOT_FOUND | KEY_UNAVAILABLE,
    description="Check the saved connection without generating text. Inspect status even when HTTP returns 200.",
)
async def test_provider_connection(provider_id: UUID, service: ProviderServiceDependency) -> ProviderCheckResponse:
    return await service.test_connection(provider_id)


@router.patch(
    "/{provider_id}", responses=NOT_FOUND | WRITE_ERRORS,
    description="Setting is_default to true switches the default connection for this provider type atomically.",
)
async def update_provider(
    provider_id: UUID, data: ProviderUpdate, service: ProviderServiceDependency,
) -> ProviderResponse:
    return await service.update(provider_id, data)


@router.delete(
    "/{provider_id}", status_code=status.HTTP_204_NO_CONTENT,
    responses=NOT_FOUND | {409: {"description": "Provider connection is used by a model profile"}},
    description="Deleting a default connection restores the worker environment settings for its provider type.",
)
async def delete_provider(provider_id: UUID, service: ProviderServiceDependency) -> None:
    await service.delete(provider_id)
