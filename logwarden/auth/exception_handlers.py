from fastapi import Request, status
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response

from logwarden.auth.exceptions import InvalidCredentialsError
from logwarden.auth.router import LOGIN_HEADERS, login


async def invalid_credentials_handler(
    request: Request,
    exc: InvalidCredentialsError,
) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_401_UNAUTHORIZED,
        content={
            "detail": "Invalid username or password",
        },
        headers={**LOGIN_HEADERS, "WWW-Authenticate": "Bearer"},
    )


async def validation_error_handler(
    request: Request,
    exc: RequestValidationError,
) -> Response:
    # FastAPI validation details can contain the submitted password.
    if request.scope.get("endpoint") is login:
        return JSONResponse(
            status_code=422,
            content={"detail": "Invalid login request"},
            headers=LOGIN_HEADERS,
        )
    return await request_validation_exception_handler(request, exc)
