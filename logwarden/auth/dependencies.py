from functools import lru_cache
from typing import Annotated
from logwarden.auth.tokens import TokenService
from logwarden.core.config import Settings
from fastapi import Depends
from pwdlib import PasswordHash

from logwarden.auth.passwords import PasswordService


@lru_cache(maxsize=1)
def get_password_service() -> PasswordService:
    return PasswordService(password_hasher=PasswordHash.recommended())


PasswordServiceDependency = Annotated[
    PasswordService,
    Depends(get_password_service),
]

@lru_cache(maxsize=1)
def get_token_service() -> TokenService:
    settings = Settings()

    secret = settings.jwt_secret_key

    if secret is None or len(secret.get_secret_value().encode()) < 32:
        raise RuntimeError(
            "JWT_SECRET_KEY must contain at least 32 bytes"
        )

    return TokenService(
        secret_key=secret,
        expire_minutes=settings.jwt_access_token_expire_minutes,
        refresh_days=settings.jwt_refresh_token_expire_days,
    )

TokenServiceDependency = Annotated[
    TokenService,
    Depends(get_token_service),
]
