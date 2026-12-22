from typing import Annotated

from fastapi import Depends

from logwarden.db.database import settings
from logwarden.db.dependencies import SessionDependency
from logwarden.evidence.repository import EvidenceRepository
from logwarden.evidence.service import EvidenceService
from logwarden.integrations.log_source import LogSourceClient


def get_evidence_service(session: SessionDependency) -> EvidenceService:
    return EvidenceService(EvidenceRepository(session), LogSourceClient(settings))


EvidenceServiceDependency = Annotated[EvidenceService, Depends(get_evidence_service)]
