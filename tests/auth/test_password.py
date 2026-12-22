import pytest
from argon2 import PasswordHasher
from pwdlib import PasswordHash

from logwarden.auth.passwords import PasswordService

pytestmark = pytest.mark.anyio


testPassword = "testPassword1234"
wrongPassword = "wrongPassword1234"


@pytest.fixture
def anyio_bakcend():
    return "asyncio"

@pytest.fixture
def password_service() -> PasswordService:
    return PasswordService(
        password_hasher=PasswordHash.recommended()
    )



async def test_password_hash(
        password_service: PasswordService,
):
    password_hash = await password_service.hash_password(testPassword)
    assert password_hash != testPassword
    assert password_hash.startswith("$argon2id$")


async def test_correct_password(
        password_service: PasswordService,
):
    password_hash = await password_service.hash_password(testPassword)
    result = await password_service.verify_password(testPassword, password_hash)
    assert result is True


async def test_incorrect_password(
        password_service: PasswordService,
):
    password_hash = await password_service.hash_password(testPassword)
    result = await password_service.verify_password(wrongPassword, password_hash)
    assert result is False


async def test_password_random_salt(
        password_service: PasswordService,
):
    hash1 = await password_service.hash_password(testPassword)
    hash2 = await password_service.hash_password(testPassword)

    assert hash1 != hash2

    assert await password_service.verify_password(testPassword, hash1)
    assert await password_service.verify_password(testPassword, hash2)


@pytest.mark.parametrize(
    "password",
    [
        "ПарольНаРусском123!",
        "Password with spaces",
        "Special!@#$%^&*()",
        "A" * 200,
    ],
)
async def test_password_round_trip(
    password_service: PasswordService,
    password: str,
):
    password_hash = await password_service.hash_password(password)
    result = await password_service.verify_password(password, password_hash)
    assert result is True