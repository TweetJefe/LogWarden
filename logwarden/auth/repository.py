from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from logwarden.auth.models import AuthSession
from logwarden.users.models import User


class AuthRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    def add(self, auth_session: AuthSession) -> None:
        self.session.add(auth_session)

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
