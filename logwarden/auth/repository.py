from uuid import UUID

from sqlalchemy import and_, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only
from sqlalchemy.sql.elements import ColumnElement

from logwarden.auth.models import AuthSession
from logwarden.users.models import User


class AuthRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    def add(self, auth_session: AuthSession) -> None:
        self.session.add(auth_session)

    @staticmethod
    def _active_for(user_id: UUID) -> ColumnElement[bool]:
        return and_(
            AuthSession.user_id == user_id,
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > func.statement_timestamp(),
        )

    async def list_active_sessions(
        self, user_id: UUID, *, limit: int, offset: int,
    ) -> list[AuthSession]:
        statement = (
            select(AuthSession)
            .options(load_only(
                AuthSession.id, AuthSession.created_at, AuthSession.refreshed_at, AuthSession.expires_at,
            ))
            .where(self._active_for(user_id))
            .order_by(AuthSession.created_at.desc(), AuthSession.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(await self.session.scalars(statement))

    async def revoke_active_session(self, user_id: UUID, session_id: UUID) -> bool:
        statement = (
            update(AuthSession)
            .where(self._active_for(user_id), AuthSession.id == session_id)
            .values(revoked_at=func.statement_timestamp())
            .returning(AuthSession.id)
        )
        return await self.session.scalar(statement) is not None

    async def revoke_active_sessions(self, user_id: UUID) -> int:
        statement = (
            update(AuthSession)
            .where(self._active_for(user_id))
            .values(revoked_at=func.statement_timestamp())
        )
        result = await self.session.execute(statement)
        return result.rowcount

    async def get_session_user(
        self, session_id: UUID, user_id: UUID, *, lock: bool = False,
    ) -> tuple[AuthSession, User] | None:
        statement = (
            select(AuthSession, User)
            .join(User, User.id == AuthSession.user_id)
            .where(AuthSession.id == session_id, AuthSession.user_id == user_id)
            .execution_options(populate_existing=True)
        )
        if lock:
            statement = statement.with_for_update(of=AuthSession)

        row = (await self.session.execute(statement)).one_or_none()
        if row is None:
            return None
        return row[0], row[1]
