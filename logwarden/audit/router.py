from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from logwarden.audit.dependencies import AuditServiceDependency
from logwarden.audit.schemas import AuditEventResponse, AuditFilters
from logwarden.auth.authorization import AUTHORIZATION_RESPONSES, require_permission
from logwarden.auth.permissions import Permission
from logwarden.auth.router import AUTH_HEADERS

router = APIRouter(prefix="/audit-logs", tags=["audit"], responses=AUTHORIZATION_RESPONSES)


@router.get(
    "",
    response_model=list[AuditEventResponse],
    response_model_exclude_unset=True,
    dependencies=[Depends(require_permission(Permission.AUDIT_READ))],
    description="Successful administrative changes, newest first. The end of the time range is exclusive.",
)
async def list_audit_events(
    filters: Annotated[AuditFilters, Query()],
    service: AuditServiceDependency,
    response: Response,
) -> list[AuditEventResponse]:
    response.headers.update(AUTH_HEADERS)
    return await service.list_events(filters)
