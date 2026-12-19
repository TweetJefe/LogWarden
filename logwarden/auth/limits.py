import hmac
from dataclasses import dataclass
from datetime import datetime, timedelta
from ipaddress import ip_address
from math import ceil

from sqlalchemy import case, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from logwarden.auth.exceptions import LoginRateLimitError
from logwarden.auth.models import LoginWindow


@dataclass(frozen=True)
class LoginScope:
    source: bytes
    account: bytes


class LoginLimiter:
    def __init__(
        self, session: AsyncSession, *, key: bytes, ip_limit: int, account_limit: int, window_seconds: int,
    ):
        self.session = session
        self.key = hmac.digest(key, b"logwarden:login-windows:v1", "sha256")
        self.ip_limit = ip_limit
        self.account_limit = account_limit
        self.window = timedelta(seconds=window_seconds)

    def scope(self, host: str, username: str) -> LoginScope:
        try:
            address = ip_address(host)
            source = str(getattr(address, "ipv4_mapped", None) or address)
        except ValueError:
            source = "unknown"
        return LoginScope(
            source=hmac.digest(self.key, f"source:{source}".encode(), "sha256"),
            account=hmac.digest(self.key, f"account:{username}".encode(), "sha256"),
        )

    async def _take(self, bucket: bytes, limit: int) -> datetime | None:
        now = func.statement_timestamp()
        expired = LoginWindow.expires_at <= now
        statement = insert(LoginWindow).values(bucket=bucket, attempts=1, expires_at=now + self.window)
        statement = statement.on_conflict_do_update(
            index_elements=[LoginWindow.bucket],
            set_={
                "attempts": case((expired, 1), else_=LoginWindow.attempts + 1),
                "expires_at": case((expired, statement.excluded.expires_at), else_=LoginWindow.expires_at),
            },
            where=or_(expired, LoginWindow.attempts < limit),
        )
        return await self.session.scalar(statement.returning(LoginWindow.expires_at))

    async def reserve(self, scope: LoginScope) -> datetime:
        async with self.session.begin():
            blocked = scope.source
            if await self._take(scope.source, self.ip_limit) is not None:
                blocked = scope.account
                deadline = await self._take(scope.account, self.account_limit)
                if deadline is not None:
                    await self._prune()
                    return deadline

            remaining = await self.session.scalar(
                select(LoginWindow.expires_at - func.statement_timestamp()).where(LoginWindow.bucket == blocked)
            )

        raise LoginRateLimitError(max(1, ceil(remaining.total_seconds())))

    async def record_success(self, scope: LoginScope, deadline: datetime) -> None:
        await self.session.execute(
            update(LoginWindow)
            .where(
                LoginWindow.bucket == scope.account,
                LoginWindow.expires_at == deadline,
                LoginWindow.attempts > 0,
            )
            .values(attempts=LoginWindow.attempts - 1)
        )

    async def _prune(self) -> None:
        expired = (
            select(LoginWindow.bucket)
            .where(LoginWindow.expires_at <= func.statement_timestamp())
            .order_by(LoginWindow.expires_at)
            .limit(32)
            .with_for_update(skip_locked=True)
        )
        await self.session.execute(
            delete(LoginWindow)
            .where(LoginWindow.bucket.in_(expired))
            .execution_options(synchronize_session=False)
        )
