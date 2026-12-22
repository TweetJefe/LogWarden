from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import AwareDatetime

from logwarden.auth.authorization import AUTHORIZATION_RESPONSES, require_permission
from logwarden.auth.permissions import Permission
from logwarden.evidence.dependencies import EvidenceServiceDependency
from logwarden.evidence.schemas import EvidenceResponse

router = APIRouter(prefix="/investigations", tags=["evidence"], responses=AUTHORIZATION_RESPONSES)


@router.put(
    "/{investigation_id}/evidence", response_model=EvidenceResponse,
    dependencies=[Depends(require_permission(Permission.EVIDENCE_CAPTURE))],
)
async def capture_evidence(
    investigation_id: UUID, service: EvidenceServiceDependency, occurred_at: AwareDatetime | None = None,
) -> EvidenceResponse:
    return await service.capture(investigation_id, occurred_at)


@router.get(
    "/{investigation_id}/evidence", response_model=EvidenceResponse,
    dependencies=[Depends(require_permission(Permission.EVIDENCE_READ))],
)
async def get_evidence(investigation_id: UUID, service: EvidenceServiceDependency) -> EvidenceResponse:
    return await service.get(investigation_id)
