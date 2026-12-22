from fastapi import Request
from fastapi.responses import JSONResponse

from logwarden.investigations.exceptions import (
    InvestigationConflictError,
    InvestigationNotFoundError,
    ReportNotFoundError,
)


async def investigation_not_found_handler(
    request: Request, exc: InvestigationNotFoundError | ReportNotFoundError,
) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": str(exc)})


async def investigation_conflict_handler(
    request: Request, exc: InvestigationConflictError,
) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": str(exc)})
