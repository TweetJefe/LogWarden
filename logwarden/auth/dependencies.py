from functools import lru_cache
from typing import Annotated

from argon2 import PasswordHasher
from fastapi import Depends
from pwdlib import PasswordHash

from logwarden.auth.passwords import PasswordService


@lru_cache(maxsize=1)
def get_password_service() -> PasswordService:
    password_hasher = PasswordHasher.recommended()

    return PasswordService(password_hasher = password_hasher)

PasswordServiceDependency = Annotated[
    PasswordService,
    Depends(get_password_service),
]