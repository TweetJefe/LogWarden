from uuid import UUID

from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from logwarden.users.enums import AdminBootstrapStatus, UserRole
from logwarden.users.models import User


class UserRepository:

    def __init__(self, session: AsyncSession):
        self.session = session

    async def lock_for_bootstrap(self) -> None:
        await self.session.execute(text("LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE"))

    async def bootstrap_status(self) -> AdminBootstrapStatus:
        users = select(User.id)
        admins = users.where(User.role == UserRole.ADMIN, User.is_active.is_(True))
        result = await self.session.execute(select(users.exists(), admins.exists()))
        has_users, has_admin = result.one()
        if has_admin:
            return AdminBootstrapStatus.EXISTING
        return AdminBootstrapStatus.BLOCKED if has_users else AdminBootstrapStatus.REQUIRED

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

    async def get_users(
        self,
        *,
        limit: int,
        offset: int,
        search: str | None,
        role: UserRole | None,
        is_active: bool | None,
    ) -> list[User]:
        statement = select(User)
        if search is not None:
            statement = statement.where(User.username.icontains(search, autoescape=True))
        if role is not None:
            statement = statement.where(User.role == role)
        if is_active is not None:
            statement = statement.where(User.is_active.is_(is_active))

        statement = (
            statement.order_by(User.created_at.desc(), User.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(await self.session.scalars(statement))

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

    async def lock_actor_and_target(self, actor_id: UUID, target_id: UUID) -> User | None:
        statement = (
            select(User)
            .where(User.id.in_([actor_id, target_id]))
            .order_by(User.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        users = await self.session.scalars(statement)
        return next((user for user in users if user.id == target_id), None)

    async def lock_admins_and_target(self, user_id: UUID) -> tuple[set[UUID], User | None]:
        active_admin = and_(User.role == UserRole.ADMIN, User.is_active.is_(True))
        statement = (
            select(User, active_admin)
            .options(defer(User.password_hash))
            .where(or_(active_admin, User.id == user_id))
            .order_by(User.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        admin_ids = set()
        target = None
        for user, is_admin in await self.session.execute(statement):
            if is_admin:
                admin_ids.add(user.id)
            if user.id == user_id:
                target = user
        return admin_ids, target

    async def save_changes(self, user: User) -> None:
        await self.session.flush()
        await self.session.refresh(user, attribute_names=["updated_at"])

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
