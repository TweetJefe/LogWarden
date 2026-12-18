from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt
import pytest
from pydantic import SecretStr

from logwarden.auth.exceptions import InvalidTokenError
from logwarden.auth.tokens import TokenService


TEST_SECRET = "a" * 64


@pytest.fixture
def token_service() -> TokenService:
    return TokenService(
        secret_key=SecretStr(TEST_SECRET),
        expire_minutes=15,
    )

def test_access_token_round_trip(
    token_service: TokenService,
):
    user_id = uuid4()

    token = token_service.create_access_token(user_id)

    result = token_service.decode_access_token(token)

    assert result == user_id

def test_invalid_token(
    token_service: TokenService,
):
    with pytest.raises(InvalidTokenError):
        token_service.decode_access_token("invalid.token")

def test_expired_token(
    token_service: TokenService,
):
    now = datetime.now(UTC)

    token = jwt.encode(
        {
            "sub": str(uuid4()),
            "iat": now - timedelta(minutes=30),
            "exp": now - timedelta(minutes=15),
            "type": "access",
        },
        TEST_SECRET,
        algorithm="HS256",
    )

    with pytest.raises(InvalidTokenError):
        token_service.decode_access_token(token)

def test_wrong_secret(
        token_service: TokenService,
):
    wrong_secret = "b" * 64
    now = datetime.now(UTC)

    token = jwt.encode(
        {
            "sub": str(uuid4()),
            "iat": now,
            "exp": now + timedelta(minutes=15),
            "type": "access",
        },
        wrong_secret,
        algorithm="HS256",
    )

    with pytest.raises(InvalidTokenError):
        token_service.decode_access_token(token)

def test_missing_exp(
        token_service: TokenService,
):
    now = datetime.now(UTC)
    token = jwt.encode(
        {
            "sub": str(uuid4()),
            "iat": now,
            "type": "access",
        },
        TEST_SECRET,
        algorithm="HS256",
    )

    with pytest.raises(InvalidTokenError):
        token_service.decode_access_token(token)

def test_wrong_type(
        token_service: TokenService,
):
    now = datetime.now(UTC)
    token = jwt.encode(
        {
            "sub": str(uuid4()),
            "iat": now,
            "exp": now + timedelta(minutes=15),
            "type": "refresh",
        },
        TEST_SECRET,
        algorithm="HS256",
    )

    with pytest.raises(InvalidTokenError):
        token_service.decode_access_token(token)

def test_invalid_subject(
        token_service: TokenService,
):
    wrong_subject = "b" * 64
    now = datetime.now(UTC)
    token = jwt.encode(
        {
            "sub": wrong_subject,
            "iat": now,
            "exp": now + timedelta(minutes=15),
            "type": "access",
        },
        TEST_SECRET,
        algorithm="HS256",
    )

    with pytest.raises(InvalidTokenError):
        token_service.decode_access_token(token)