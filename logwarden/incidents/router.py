from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status

from logwarden.auth.authorization import AUTHORIZATION_RESPONSES, require_permission
from logwarden.auth.permissions import Permission
from logwarden.incidents.dependencies import IncidentServiceDependency
from logwarden.incidents.enums import IncidentSource, IncidentStatus
from logwarden.incidents.schemas import (
    IncidentCreate,
    IncidentResponse,
    IncidentStatusChangeResponse,
    IncidentStatusUpdate,
    IncidentUpdate,
)
from logwarden.users.schemas import UserResponse

router = APIRouter(prefix="/incidents", tags=["incidents"], responses=AUTHORIZATION_RESPONSES)


@router.post(
    "",
    response_model=IncidentResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permission(Permission.INCIDENT_CREATE))],
    responses={404: {"description": "Service not found"}, 409: {"description": "Ambiguous or conflicting service"}},
)
async def create_incident(
    incident: IncidentCreate, service: IncidentServiceDependency,
) -> IncidentResponse:
    return await service.create(incident)


@router.get(
    "/{incident_id}",
    response_model=IncidentResponse,
    dependencies=[Depends(require_permission(Permission.INCIDENT_READ))],
)
async def get_incident(
    incident_id: UUID, service: IncidentServiceDependency,
) -> IncidentResponse:
    return await service.get_by_id(incident_id)


@router.get(
    "",
    response_model=list[IncidentResponse],
    dependencies=[Depends(require_permission(Permission.INCIDENT_READ))],
)
async def get_incidents(
    service: IncidentServiceDependency,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=2**63 - 1),
    status: IncidentStatus | None = None,
    service_id: UUID | None = None,
    group_id: UUID | None = None,
    source: IncidentSource | None = None,
) -> list[IncidentResponse]:
    return await service.get_incidents(
        limit=limit, offset=offset, status=status, service_id=service_id, group_id=group_id, source=source,
    )


@router.patch(
    "/{incident_id}/status",
    responses={404: {"description": "Incident not found"}, 409: {"description": "Invalid status transition"}},
)
async def change_status(
    incident_id: UUID,
    data: IncidentStatusUpdate,
    service: IncidentServiceDependency,
    actor: Annotated[UserResponse, Depends(require_permission(Permission.INCIDENT_UPDATE))],
) -> IncidentResponse:
    return await service.change_status(incident_id, data.status, actor.id)


@router.get(
    "/{incident_id}/status-history",
    dependencies=[Depends(require_permission(Permission.INCIDENT_READ))],
    responses={404: {"description": "Incident not found"}},
)
async def status_history(
    incident_id: UUID,
    service: IncidentServiceDependency,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=2**63 - 1),
) -> list[IncidentStatusChangeResponse]:
    return await service.status_history(incident_id, limit, offset)


@router.patch(
    "/{incident_id}",
    response_model=IncidentResponse,
    dependencies=[Depends(require_permission(Permission.INCIDENT_UPDATE))],
    responses={
        404: {"description": "Incident or service not found"},
        409: {"description": "Ambiguous or conflicting service"},
    },
)
async def update_incident(
    incident_id: UUID, data: IncidentUpdate, service: IncidentServiceDependency,
) -> IncidentResponse:
    return await service.update(incident_id=incident_id, data=data)


@router.delete(
    "/{incident_id}",
    status_code=204,
    response_class=Response,
    dependencies=[Depends(require_permission(Permission.INCIDENT_DELETE))],
)
async def delete_incident(incident_id: UUID, service: IncidentServiceDependency) -> Response:
    await service.delete_incident(incident_id)
    return Response(status_code=204)
