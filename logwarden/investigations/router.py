
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response

from logwarden.auth.authorization import AUTHORIZATION_RESPONSES, require_permission
from logwarden.auth.permissions import Permission
from logwarden.investigations.dependencies import InvestigationServiceDependency
from logwarden.investigations.investigation_status import InvestigationSource
from logwarden.investigations.schemas import (
    InvestigationCreate,
    InvestigationDetail,
    InvestigationResponse,
    InvestigationUpdate,
)

router = APIRouter(prefix="/investigations", tags=["investigations"], responses=AUTHORIZATION_RESPONSES)


@router.post(
    "", response_model=InvestigationResponse, status_code=201,
    dependencies=[Depends(require_permission(Permission.INVESTIGATION_CREATE))],
)
async def create_investigation(
    data: InvestigationCreate, service: InvestigationServiceDependency,
) -> InvestigationResponse:
    return await service.create(data)


@router.get(
    "", response_model=list[InvestigationResponse],
    dependencies=[Depends(require_permission(Permission.INVESTIGATION_LIST))],
)
async def get_investigations(
    service: InvestigationServiceDependency,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    incident_id: UUID | None = None,
    source: InvestigationSource | None = None,
) -> list[InvestigationResponse]:
    return await service.get_investigations(limit, offset, incident_id, source)


@router.post(
    "/{investigation_id}/start", response_model=InvestigationResponse, status_code=202,
    responses={200: {"model": InvestigationResponse, "description": "Investigation already finished"}},
    dependencies=[Depends(require_permission(Permission.INVESTIGATION_START))],
)
async def start_investigation(
    investigation_id: UUID, service: InvestigationServiceDependency, response: Response,
) -> InvestigationResponse:
    investigation = await service.start(investigation_id)
    if investigation.status in {"completed", "failed", "cancelled"}:
        response.status_code = 200
    return investigation


@router.get(
    "/{investigation_id}", response_model=InvestigationDetail,
    dependencies=[Depends(require_permission(Permission.INVESTIGATION_READ))],
)
async def get_investigation(
    investigation_id: UUID, service: InvestigationServiceDependency,
) -> InvestigationDetail:
    return await service.get_by_id(investigation_id)


@router.patch(
    "/{investigation_id}", response_model=InvestigationResponse,
    dependencies=[Depends(require_permission(Permission.INVESTIGATION_UPDATE))],
)
async def update_investigation(
    investigation_id: UUID, data: InvestigationUpdate,
    service: InvestigationServiceDependency,
) -> InvestigationResponse:
    return await service.update(investigation_id, data)


@router.delete(
    "/{investigation_id}", status_code=204, response_class=Response,
    dependencies=[Depends(require_permission(Permission.INVESTIGATION_DELETE))],
)
async def delete_investigation(
    investigation_id: UUID, service: InvestigationServiceDependency,
) -> Response:
    await service.delete(investigation_id)
    return Response(status_code=204)
