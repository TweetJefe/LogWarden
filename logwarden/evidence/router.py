from uuid import UUID

from fastapi import APIRouter
from pydantic import AwareDatetime

from logwarden.evidence.dependencies import EvidenceServiceDependency
from logwarden.evidence.schemas import EvidenceResponse

router = APIRouter(prefix="/investigations", tags=["evidence"])


@router.put("/{investigation_id}/evidence", response_model=EvidenceResponse)
async def capture_evidence(
    investigation_id: UUID, service: EvidenceServiceDependency, occurred_at: AwareDatetime | None = None,
) -> EvidenceResponse:
    return await service.capture(investigation_id, occurred_at)


@router.get("/{investigation_id}/evidence", response_model=EvidenceResponse)
async def get_evidence(investigation_id: UUID, service: EvidenceServiceDependency) -> EvidenceResponse:
    return await service.get(investigation_id)
