from fastapi import Request
from fastapi.responses import JSONResponse

from logwarden.services.exceptions import InvalidLogPathError, ServiceConflictError, ServiceNotFoundError


async def service_not_found_handler(request: Request, exc: ServiceNotFoundError) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": "Service not found"})


async def service_conflict_handler(request: Request, exc: ServiceConflictError) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": str(exc)})


async def invalid_log_path_handler(request: Request, exc: InvalidLogPathError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": "Invalid log path under LOG_SOURCE_ROOT"})
