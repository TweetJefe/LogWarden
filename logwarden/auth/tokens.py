from datetime import UTC, datetime, timedelta
from uuid import UUID

import jwt
from pydantic import SecretStr

from logwarden.auth.exceptions import InvalidTokenError

class TokenService:
    ALGORITHM = "HS256"

    def __init__(
            self,
            secret_key: SecretStr,
            expire_minutes: int,
    ):
        self.secret_key = secret_key
        self.expire_minutes = expire_minutes

    def create_access_token(
            self,
            user_id: UUID
    ) -> str:
        now = datetime.now(UTC)

        payload = {
            "sub": str(user_id),
            "iat": now,
            "exp": now + timedelta(minutes=self.expire_minutes),
            "type": "access",
        }

        return jwt.encode(
            payload,
            self.secret_key.get_secret_value(),
            algorithm=self.ALGORITHM
        )

    def decode_access_token(
            self,
            token: str,
    ) -> UUID:
        try:
            payload = jwt.decode(
                token,
                self.secret_key.get_secret_value(),
                algorithms=[self.ALGORITHM],
                options={
                    "require": ["sub", "iat", "exp", "type"],
                },
            )

            if payload["type"] != "access":
                raise InvalidTokenError("Invalid token")

            return UUID(payload["sub"])

        except (jwt.InvalidTokenError, ValueError, TypeError) as exc:
            raise InvalidTokenError("Invalid token") from exc