from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import AwareDatetime

from logwarden.auth.authorization import AUTHORIZATION_RESPONSES, require_permission
from logwarden.auth.permissions import Permission
from logwarden.services.dependencies import ServiceRegistryDependency
from logwarden.services.schemas import (
    DeploymentCreate, DeploymentResponse, MonitoringStatus, ServiceCreate, ServiceFilters, ServiceResponse, ServiceUpdate,
)

router = APIRouter(prefix="/services", tags=["services"], responses=AUTHORIZATION_RESPONSES)


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permission(Permission.SERVICE_MANAGE))],
    responses={409: {"description": "Service already exists in this environment"}},
)
async def create_service(data: ServiceCreate, registry: ServiceRegistryDependency) -> ServiceResponse:
    return await registry.create(data)


@router.get("", dependencies=[Depends(require_permission(Permission.SERVICE_READ))])
async def list_services(
    filters: Annotated[ServiceFilters, Query()], registry: ServiceRegistryDependency,
) -> list[ServiceResponse]:
    return await registry.list_services(filters)


@router.get(
    "/{service_id}",
    dependencies=[Depends(require_permission(Permission.SERVICE_READ))],
    responses={404: {"description": "Service not found"}},
)
async def get_service(service_id: UUID, registry: ServiceRegistryDependency) -> ServiceResponse:
    return await registry.get(service_id)


@router.post(
    "/{service_id}/deployments", status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permission(Permission.SERVICE_MANAGE))],
    responses={404: {"description": "Service not found"}, 409: {"description": "Repository or deployment conflict"}},
)
async def record_deployment(
    service_id: UUID, data: DeploymentCreate, registry: ServiceRegistryDependency,
) -> DeploymentResponse:
    return await registry.record_deployment(service_id, data)


@router.get(
    "/{service_id}/deployments",
    dependencies=[Depends(require_permission(Permission.SERVICE_READ))],
    responses={404: {"description": "Service not found"}},
)
async def list_deployments(
    service_id: UUID, registry: ServiceRegistryDependency,
    at: AwareDatetime | None = Query(None, description="Deployments at or before this time, excluding repositories already detached then"),
    limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0, le=2**63 - 1),
) -> list[DeploymentResponse]:
    return await registry.deployments(service_id, at=at, limit=limit, offset=offset)


@router.get(
    "/{service_id}/monitoring",
    dependencies=[Depends(require_permission(Permission.SERVICE_READ))],
    responses={404: {"description": "Service not found"}},
)
async def get_monitoring_status(service_id: UUID, registry: ServiceRegistryDependency) -> MonitoringStatus:
    return await registry.monitoring_status(service_id)


@router.patch(
    "/{service_id}",
    dependencies=[Depends(require_permission(Permission.SERVICE_MANAGE))],
    responses={404: {"description": "Service not found"}, 409: {"description": "Service identity conflict"}},
)
async def update_service(
    service_id: UUID, data: ServiceUpdate, registry: ServiceRegistryDependency,
) -> ServiceResponse:
    return await registry.update(service_id, data)


@router.delete(
    "/{service_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_permission(Permission.SERVICE_MANAGE))],
    responses={404: {"description": "Service not found"}, 409: {"description": "Service has incidents"}},
)
async def delete_service(service_id: UUID, registry: ServiceRegistryDependency) -> Response:
    await registry.delete(service_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
