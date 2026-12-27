
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Response

from logwarden.auth.authorization import AUTHORIZATION_RESPONSES, require_permission
from logwarden.auth.permissions import Permission
from logwarden.auth.router import AUTH_HEADERS
from logwarden.investigations.dependencies import InvestigationServiceDependency
from logwarden.investigations.investigation_status import InvestigationSource
from logwarden.investigations.schemas import (
    InvestigationCreate,
    InvestigationDetail,
    InvestigationResponse,
    InvestigationUpdate,
)
from logwarden.investigations.usage import UsagePeriod, UsageProvider, UsageSummary
from logwarden.reports.export import ReportFormat, render_report
from logwarden.reports.models import Report

router = APIRouter(prefix="/investigations", tags=["investigations"], responses=AUTHORIZATION_RESPONSES)


@router.post(
    "", response_model=InvestigationResponse, status_code=201,
    description=(
        "Select model_profile_id or supply both model_provider and model_name. "
        "Override individual stages with agent_profile_ids (log, git, api, code, investigator). "
        "Optionally allow all stages to send their inputs to up to three ordered fallback_profile_ids."
    ),
    responses={404: {"description": "Incident or profile not found"}, 409: {"description": "Profile unavailable"}},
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


@router.get(
    "/usage", response_model=UsageSummary,
    dependencies=[Depends(require_permission(Permission.AI_USAGE_READ))],
    description=(
        "Usage by finish time in UTC. Defaults to OpenRouter unless a connection is selected. "
        "Use provider=all for all providers."
    ),
)
async def get_usage(
    service: InvestigationServiceDependency, response: Response, period: UsagePeriod = UsagePeriod.MONTH,
    provider: UsageProvider | None = None, provider_id: UUID | None = None,
) -> UsageSummary:
    response.headers.update(AUTH_HEADERS)
    return await service.usage(period, provider, provider_id)


@router.post(
    "/{investigation_id}/start", response_model=InvestigationResponse, status_code=202,
    responses={
        200: {"model": InvestigationResponse, "description": "Investigation already finished"},
        409: {"description": "Selected model profile or connection is no longer available"},
    },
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
    diagnostics: bool = Header(False, alias="X-LogWarden-Generation-Diagnostics"),
) -> InvestigationDetail:
    detail = await service.get_by_id(investigation_id)
    if not diagnostics and detail.result is not None:
        detail.result.generation_attempts = tuple(
            attempt.model_copy(update={"diagnostics": None}) for attempt in detail.result.generation_attempts
        )
    return detail


@router.get(
    "/{investigation_id}/report",
    response_class=Response,
    responses={
        200: {
            "model": Report,
            "description": "Saved investigation report",
            "content": {"text/markdown": {"schema": {"type": "string"}}},
        },
        404: {"description": "Investigation or final report not found"},
    },
    dependencies=[Depends(require_permission(Permission.INVESTIGATION_READ))],
)
async def download_report(
    investigation_id: UUID, service: InvestigationServiceDependency,
    file_format: ReportFormat = Query(default=ReportFormat.MARKDOWN, alias="format"),
) -> Response:
    report = await service.get_report(investigation_id)
    return Response(
        content=render_report(report, file_format),
        media_type=file_format.media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{file_format.filename(investigation_id)}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.patch(
    "/{investigation_id}", response_model=InvestigationResponse,
    responses={404: {"description": "Investigation or profile not found"}, 409: {"description": "Update conflict"}},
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
