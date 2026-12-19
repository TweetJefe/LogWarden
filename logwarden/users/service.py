from uuid import UUID

from sqlalchemy.exc import IntegrityError

from logwarden.auth.exceptions import PermissionDeniedError
from logwarden.auth.passwords import PasswordService
from logwarden.users.enums import UserRole
from logwarden.users.exceptions import LastActiveAdminError, UsernameTakenError, UserNotFoundError
from logwarden.users.repository import UserRepository
from logwarden.users.schemas import UserCreate, UserResponse, UserUpdate


class UserService:

    def __init__(
        self,
        repository: UserRepository,
        password_service: PasswordService,
    ):
        self.repository = repository
        self.password_service = password_service

    async def create_user(
            self,
            data: UserCreate,
            *,
            role: UserRole = UserRole.VIEWER
    ) -> UserResponse:
        hashed_password = await self.password_service.hash_password(
            data.password.get_secret_value()
        )

        async with self.repository.session.begin():
            user = await self.repository.create(
                username = data.username,
                password_hash = hashed_password,
                role = role,
            )

            if user is None:
                raise UsernameTakenError(
                    "Username is already in use"
                )
            return UserResponse.model_validate(user)

    async def get_users(
        self,
        *,
        limit: int,
        offset: int,
        search: str | None = None,
        role: UserRole | None = None,
        is_active: bool | None = None,
    ) -> list[UserResponse]:
        async with self.repository.session.begin():
            users = await self.repository.get_users(
                limit=limit,
                offset=offset,
                search=search,
                role=role,
                is_active=is_active,
            )
            return [UserResponse.model_validate(user) for user in users]

    async def get_user_by_id(self, user_id: UUID) -> UserResponse:
        async with self.repository.session.begin():
            user = await self.repository.get_by_id(user_id)
            if user is None:
                raise UserNotFoundError("User not found")
            return UserResponse.model_validate(user)

    async def get_user_by_username(self, username: str) -> UserResponse:
        async with self.repository.session.begin():
            user = await self.repository.get_by_username(username)
            if user is None:
                raise UserNotFoundError("User not found")
            return UserResponse.model_validate(user)

    async def update_user(
            self,
            data: UserUpdate,
            user_id: UUID,
    ) -> UserResponse:
        try:
            async with self.repository.session.begin():
                updated = await self.repository.update(
                    user_id=user_id,
                    username=data.username,
                )

                if updated is None:
                    raise UserNotFoundError(
                        "User not found"
                    )

                return UserResponse.model_validate(updated)

        except IntegrityError as exc:
            diag = getattr(exc.orig, "diag", None)

            if (
                    getattr(exc.orig, "sqlstate", None) == "23505"
                    and getattr(diag, "constraint_name", None)
                    == "uq_users_username"
            ):
                raise UsernameTakenError(
                    "Username is already in use"
                ) from exc

            raise

    async def change_role(
        self,
        *,
        actor_id: UUID,
        user_id: UUID,
        role: UserRole,
    ) -> UserResponse:
        async with self.repository.session.begin():
            admin_ids, user = await self.repository.lock_admins_and_target(user_id)
            if actor_id not in admin_ids:
                raise PermissionDeniedError()

            if user is None:
                raise UserNotFoundError("User not found")

            if role != UserRole.ADMIN and admin_ids == {user_id}:
                raise LastActiveAdminError("At least one active administrator is required")

            if user.role != role:
                await self.repository.update_role(user, role)

            return UserResponse.model_validate(user)
