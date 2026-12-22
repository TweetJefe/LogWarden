from typing import Annotated

from fastapi import Depends

from logwarden.audit.repository import AuditRepository
from logwarden.audit.service import AuditService
from logwarden.db.dependencies import SessionDependency


def get_audit_service(session: SessionDependency) -> AuditService:
    return AuditService(AuditRepository(session))


AuditServiceDependency = Annotated[AuditService, Depends(get_audit_service)]
