from functools import lru_cache
from typing import Annotated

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