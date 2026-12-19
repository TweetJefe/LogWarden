from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt
import pytest

from logwarden.auth.exceptions import InvalidTokenError
from logwarden.auth.tokens import TokenService


@pytest.fixture
def claims():
    now = datetime.now(UTC)
    return {
        "sub": str(uuid4()),
        "sid": str(uuid4()),
        "jti": str(uuid4()),
        "iat": now,
        "exp": now + timedelta(minutes=10),
        "type": "access",
    }


def test_pair_round_trip(token_service: TokenService):
    user_id, session_id, refresh_jti = uuid4(), uuid4(), uuid4()
    pair = token_service.issue_pair(
        user_id=user_id, session_id=session_id, refresh_jti=refresh_jti,
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )
    access = token_service.decode_access_token(pair.access_token)
    refresh = token_service.decode_refresh_token(pair.refresh_token)
    assert access.user_id == refresh.user_id == user_id
    assert access.session_id == refresh.session_id == session_id
    assert access.jti != refresh.jti == refresh_jti
    assert pair.expires_in == token_service.expire_minutes * 60
    with pytest.raises(InvalidTokenError):
        token_service.decode_access_token(pair.refresh_token)
    with pytest.raises(InvalidTokenError):
        token_service.decode_refresh_token(pair.access_token)


def test_access_lifetime_capped_by_session(token_service: TokenService):
    pair = token_service.issue_pair(
        user_id=uuid4(), session_id=uuid4(), refresh_jti=uuid4(),
        expires_at=datetime.now(UTC) + timedelta(seconds=30),
    )
    assert 0 < pair.expires_in <= 30


@pytest.mark.parametrize("field", ["sub", "sid", "jti", "iat", "exp", "type"])
def test_missing_claim(token_service: TokenService, claims, field):
    del claims[field]
    token = jwt.encode(claims, token_service.secret_key.get_secret_value(), algorithm="HS256")
    with pytest.raises(InvalidTokenError):
        token_service.decode_access_token(token)


@pytest.mark.parametrize("field", ["sub", "sid", "jti"])
@pytest.mark.parametrize("value", ["not-a-uuid", 42])
def test_invalid_identifier(token_service: TokenService, claims, field, value):
    claims[field] = value
    token = jwt.encode(claims, token_service.secret_key.get_secret_value(), algorithm="HS256")
    with pytest.raises(InvalidTokenError):
        token_service.decode_access_token(token)


@pytest.mark.parametrize("kind", ["access", "refresh"])
@pytest.mark.parametrize("reason", ["expired", "wrong_key", "malformed"])
def test_invalid_token(token_service: TokenService, claims, kind, reason):
    claims["type"] = kind
    if reason == "expired":
        claims["iat"] -= timedelta(minutes=10)
        claims["exp"] = datetime.now(UTC) - timedelta(minutes=1)
    key = "b" * 64 if reason == "wrong_key" else token_service.secret_key.get_secret_value()
    token = jwt.encode(claims, key, algorithm="HS256")
    if reason == "malformed":
        token = "invalid.token"
    decode = token_service.decode_access_token if kind == "access" else token_service.decode_refresh_token
    with pytest.raises(InvalidTokenError):
        decode(token)


@pytest.mark.parametrize("field", ["iat", "exp"])
def test_timestamp_must_be_an_integer(token_service: TokenService, claims, field):
    claims[field] = str(int(claims[field].timestamp()))
    token = jwt.encode(claims, token_service.secret_key.get_secret_value(), algorithm="HS256")
    with pytest.raises(InvalidTokenError):
        token_service.decode_access_token(token)
