from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from logwarden.users.enums import UserRole
from logwarden.users.models import User


class UserRepository:

    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_by_id(
            self,
            user_id: UUID,
    ) -> User | None:
        return await self.session.get(User, user_id)

    async def get_by_username(
            self,
            username: str,
    ) -> User | None:
        statement = select(User).where(User.username == username)

        return await self.session.scalar(statement)

    async def create(
            self,
            *,
            username: str,
            password_hash: str,
            role: UserRole,
    ) -> User | None:
        statement = (
            insert(User)
            .values(
                username=username,
                password_hash=password_hash,
                role=role,
            )
            .on_conflict_do_nothing(
                constraint="uq_users_username",
            )
            .returning(User)
        )

        return await self.session.scalar(statement)

    async def update(
            self,
            *,
            user_id: UUID,
            username: str,
    ) -> User | None:
        statement = (update(User)
        .where(User.id == user_id,)
                     .values(username=username)
                     .returning(User))

        return await self.session.scalar(statement)

    async def record_login(
            self,
            *,
            user_id: UUID,
            username: str,
            password_hash: str,
    ) -> bool:
        statement = (
            update(User)
            .where(
                User.id == user_id,
                User.username == username,
                User.is_active.is_(True),
                User.password_hash == password_hash,
            )
            .values(last_login_at=func.now())
            .returning(User.id)
        )

        result = await self.session.scalar(statement)

        return result is not None
