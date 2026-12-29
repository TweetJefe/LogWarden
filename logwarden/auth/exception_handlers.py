from fastapi import Request, status
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response

from logwarden.auth.audit import audit
from logwarden.auth.exceptions import (
    InvalidCredentialsError,
    InvalidTokenError,
    LoginRateLimitError,
    PermissionDeniedError,
    SessionNotFoundError,
)
from logwarden.auth.router import AUTH_HEADERS, change_password, login, refresh
from logwarden.users.router import (
    change_user_role,
    change_user_status,
    create_user,
    reset_user_password,
    update_user,
)


async def login_rate_limit_handler(request: Request, exc: LoginRateLimitError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        content={"detail": "Too many login attempts"},
        headers={**AUTH_HEADERS, "Retry-After": str(exc.retry_after)},
    )


async def invalid_credentials_handler(
    request: Request,
    exc: InvalidCredentialsError,
) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_401_UNAUTHORIZED,
        content={
            "detail": "Invalid username or password",
        },
        headers={**AUTH_HEADERS, "WWW-Authenticate": "Bearer"},
    )


async def invalid_token_handler(
    request: Request,
    exc: InvalidTokenError,
) -> JSONResponse:
    if request.scope.get("endpoint") is refresh:
        audit("auth.refresh.rejected", warning=True)
        return JSONResponse(
            status_code=401,
            content={"detail": "Invalid or expired refresh token"},
            headers=AUTH_HEADERS,
        )
    audit("auth.access.rejected", warning=True)
    return JSONResponse(
        status_code=status.HTTP_401_UNAUTHORIZED,
        content={"detail": "Invalid or missing access token"},
        headers={**AUTH_HEADERS, "WWW-Authenticate": "Bearer"},
    )


async def session_not_found_handler(request: Request, exc: SessionNotFoundError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content={"detail": "Active session not found"},
        headers=AUTH_HEADERS,
    )


async def permission_denied_handler(
    request: Request,
    exc: PermissionDeniedError,
) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_403_FORBIDDEN,
        content={"detail": "Insufficient permissions"},
        headers=AUTH_HEADERS,
    )


async def validation_error_handler(
    request: Request,
    exc: RequestValidationError,
) -> Response:
    endpoint = request.scope.get("endpoint")
    tags = getattr(request.scope.get("route"), "tags", ())
    if "model-profiles" in tags:
        return JSONResponse(status_code=422, content={"detail": "Invalid model profile request"}, headers=AUTH_HEADERS)
    if "git-connections" in tags:
        return JSONResponse(status_code=422, content={"detail": "Invalid Git connection request"}, headers=AUTH_HEADERS)
    if "providers" in tags:
        return JSONResponse(
            status_code=422, content={"detail": "Invalid provider request"}, headers=AUTH_HEADERS,
        )
    if endpoint in (change_password, reset_user_password):
        return JSONResponse(
            status_code=422,
            content={"detail": "Invalid password change request"},
            headers=AUTH_HEADERS,
        )
    if endpoint in (create_user, update_user, change_user_role, change_user_status):
        return JSONResponse(
            status_code=422,
            content={"detail": "Invalid user request"},
            headers=AUTH_HEADERS,
        )
    if endpoint in (login, refresh):
        action = "login" if endpoint is login else "refresh"
        audit(f"auth.{action}.invalid_request", warning=True)
        return JSONResponse(
            status_code=422,
            content={"detail": f"Invalid {action} request"},
            headers=AUTH_HEADERS,
        )
    return await request_validation_exception_handler(request, exc)
