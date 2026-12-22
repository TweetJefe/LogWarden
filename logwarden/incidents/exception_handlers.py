from fastapi import Request
from fastapi.responses import JSONResponse

from logwarden.incidents.exceptions import IncidentConflictError, IncidentNotFoundError


async def incident_not_found_handler(
    request: Request,
    exc: IncidentNotFoundError,
) -> JSONResponse:
    return JSONResponse(
        status_code=404,
        content={"detail": str(exc)},
    )


async def incident_conflict_handler(
    request: Request, exc: IncidentConflictError,
) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": str(exc)})
