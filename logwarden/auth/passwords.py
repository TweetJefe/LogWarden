import asyncio

from pwdlib import PasswordHash

class PasswordService:

    def __init__(self, password_hasher: PasswordHash):
        self.password_hasher = password_hasher
        self.dummy_hash = password_hasher.hash("dummy-password")


    async def hash_password(
            self,
            password: str
    ) -> str:
        return await asyncio.to_thread(
            self.password_hasher.hash,
            password
        )

    async def verify_password(
            self,
            password: str,
            hashed_password: str
    ) -> bool:
        return await asyncio.to_thread(
            self.password_hasher.verify,
            password,
            hashed_password
        )