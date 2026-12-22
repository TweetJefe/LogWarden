from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

import jwt
from pydantic import SecretStr

from logwarden.auth.exceptions import InvalidTokenError
from logwarden.auth.schemas import TokenResponse


@dataclass(frozen=True)
class TokenClaims:
    user_id: UUID
    session_id: UUID
    jti: UUID


class TokenService:
    ALGORITHM = "HS256"

    def __init__(self, secret_key: SecretStr, expire_minutes: int, refresh_days: int = 7):
        self.secret_key = secret_key
        self.expire_minutes = expire_minutes
        self.session_lifetime = timedelta(days=refresh_days)

    def issue_pair(
        self, *, user_id: UUID, session_id: UUID, refresh_jti: UUID, expires_at: datetime,
    ) -> TokenResponse:
        now = int(datetime.now(UTC).timestamp())
        deadline = int(expires_at.timestamp())
        access_exp = min(now + self.expire_minutes * 60, deadline)
        if access_exp <= now:
            raise InvalidTokenError()

        claims = {"sub": str(user_id), "sid": str(session_id), "iat": now}
        key = self.secret_key.get_secret_value()
        access = jwt.encode(
            {**claims, "type": "access", "jti": str(uuid4()), "exp": access_exp},
            key, algorithm=self.ALGORITHM,
        )
        refresh = jwt.encode(
            {**claims, "type": "refresh", "jti": str(refresh_jti), "exp": deadline},
            key, algorithm=self.ALGORITHM,
        )
        return TokenResponse(access_token=access, refresh_token=refresh, expires_in=access_exp - now)

    def decode_access_token(self, token: str) -> TokenClaims:
        return self._decode(token, "access")

    def decode_refresh_token(self, token: str) -> TokenClaims:
        return self._decode(token, "refresh")

    def _decode(self, token: str, expected: Literal["access", "refresh"]) -> TokenClaims:
        if len(token) > 4096:
            raise InvalidTokenError()
        try:
            payload = jwt.decode(
                token,
                self.secret_key.get_secret_value(),
                algorithms=[self.ALGORITHM],
                options={"require": ["sub", "sid", "jti", "iat", "exp", "type"]},
            )
            if type(payload["iat"]) is not int or type(payload["exp"]) is not int:
                raise InvalidTokenError()
            if payload["exp"] <= payload["iat"] or payload["type"] != expected:
                raise InvalidTokenError()
            if not all(isinstance(payload[key], str) for key in ("sub", "sid", "jti")):
                raise InvalidTokenError()
            return TokenClaims(
                user_id=UUID(payload["sub"]),
                session_id=UUID(payload["sid"]),
                jti=UUID(payload["jti"]),
            )
        except (jwt.InvalidTokenError, ValueError, TypeError, OverflowError) as exc:
            raise InvalidTokenError() from exc
