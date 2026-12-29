from fastapi import Request
from fastapi.responses import JSONResponse

from logwarden.auth.router import AUTH_HEADERS
from logwarden.git_integrations.exceptions import (
    GitConnectionConflictError, GitConnectionNotFoundError, GitCredentialError,
)


async def git_connection_not_found_handler(request: Request, exc: GitConnectionNotFoundError) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": "Git connection not found"}, headers=AUTH_HEADERS)


async def git_connection_conflict_handler(request: Request, exc: GitConnectionConflictError) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": str(exc)}, headers=AUTH_HEADERS)


async def git_credential_handler(request: Request, exc: GitCredentialError) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": "Git token storage unavailable"}, headers=AUTH_HEADERS)
