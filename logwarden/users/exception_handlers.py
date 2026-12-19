from fastapi import Request, status
from fastapi.responses import JSONResponse

from logwarden.users.exceptions import LastActiveAdminError, UsernameTakenError, UserNotFoundError


async def user_not_found_handler(request: Request, exc: UserNotFoundError) -> JSONResponse:
    return JSONResponse(status_code=status.HTTP_404_NOT_FOUND, content={"detail": str(exc)})


async def username_taken_handler(request: Request, exc: UsernameTakenError) -> JSONResponse:
    return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"detail": str(exc)})


async def last_active_admin_handler(request: Request, exc: LastActiveAdminError) -> JSONResponse:
    return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"detail": str(exc)})
