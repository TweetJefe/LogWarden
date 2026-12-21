from fastapi import Request
from fastapi.responses import JSONResponse

from logwarden.auth.router import AUTH_HEADERS
from logwarden.model_profiles.exceptions import ProfileConflictError, ProfileNotFoundError


async def profile_not_found_handler(request: Request, exc: ProfileNotFoundError) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": "Model profile not found"}, headers=AUTH_HEADERS)


async def profile_conflict_handler(request: Request, exc: ProfileConflictError) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": str(exc)}, headers=AUTH_HEADERS)
