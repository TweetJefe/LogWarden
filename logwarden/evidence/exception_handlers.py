from fastapi import Request
from fastapi.responses import JSONResponse

from logwarden.evidence.exceptions import EvidenceConflictError, EvidenceNotFoundError


async def evidence_not_found_handler(request: Request, exc: EvidenceNotFoundError) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": str(exc)})


async def evidence_conflict_handler(request: Request, exc: EvidenceConflictError) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": str(exc)})
