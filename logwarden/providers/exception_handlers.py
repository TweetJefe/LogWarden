from fastapi import Request
from fastapi.responses import JSONResponse

from logwarden.auth.router import AUTH_HEADERS
from logwarden.providers.exceptions import InvalidProviderError, ProviderConflictError, ProviderNotFoundError
from logwarden.providers.secrets import ProviderSecretError


async def provider_not_found_handler(request: Request, exc: ProviderNotFoundError) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": "Provider connection not found"}, headers=AUTH_HEADERS)


async def provider_conflict_handler(request: Request, exc: ProviderConflictError) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": str(exc)}, headers=AUTH_HEADERS)


async def invalid_provider_handler(request: Request, exc: InvalidProviderError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": "Invalid provider request"}, headers=AUTH_HEADERS)


async def provider_secret_handler(request: Request, exc: ProviderSecretError) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": "Provider key storage unavailable"}, headers=AUTH_HEADERS)
