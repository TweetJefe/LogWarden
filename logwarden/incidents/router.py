from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status

from logwarden.auth.authorization import AUTHORIZATION_RESPONSES, require_permission
from logwarden.auth.permissions import Permission
from logwarden.incidents.dependencies import IncidentServiceDependency
from logwarden.incidents.schemas import IncidentCreate, IncidentResponse, IncidentUpdate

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
    offset: int = Query(default=0, ge=0),
) -> list[IncidentResponse]:
    return await service.get_incidents(limit=limit, offset=offset)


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
