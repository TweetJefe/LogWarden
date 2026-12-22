from uuid import UUID

from sqlalchemy.exc import IntegrityError

from logwarden.audit.enums import AuditAction
from logwarden.audit.schemas import AuditDetails
from logwarden.audit.service import AuditService
from logwarden.auth.exceptions import PermissionDeniedError
from logwarden.auth.passwords import PasswordService
from logwarden.auth.repository import AuthRepository
from logwarden.users.enums import AdminBootstrapStatus, UserRole
from logwarden.users.exceptions import LastActiveAdminError, UsernameTakenError, UserNotFoundError
from logwarden.users.models import User
from logwarden.users.repository import UserRepository
from logwarden.users.schemas import UserCreate, UserResponse, UserUpdate


class UserService:

    def __init__(
        self,
        repository: UserRepository,
        auth_repository: AuthRepository,
        audit_service: AuditService,
        password_service: PasswordService,
    ):
        self.repository = repository
        self.auth_repository = auth_repository
        self.audit_service = audit_service
        self.password_service = password_service

    async def create_user(
        self,
        data: UserCreate,
        *,
        actor_id: UUID | None = None,
        role: UserRole = UserRole.VIEWER,
    ) -> UserResponse:
        hashed_password = await self.password_service.hash_password(
            data.password.get_secret_value()
        )

        async with self.repository.session.begin():
            return await self._insert_user(data.username, hashed_password, role, actor_id)

    async def bootstrap_admin(self, data: UserCreate | None = None) -> AdminBootstrapStatus:
        if data is None:
            async with self.repository.session.begin():
                return await self.repository.bootstrap_status()

        password_hash = await self.password_service.hash_password(data.password.get_secret_value())
        async with self.repository.session.begin():
            await self.repository.lock_for_bootstrap()
            status = await self.repository.bootstrap_status()
            if status != AdminBootstrapStatus.REQUIRED:
                return status
            await self._insert_user(data.username, password_hash, UserRole.ADMIN, None)
            return AdminBootstrapStatus.CREATED

    async def _insert_user(
        self, username: str, hashed_password: str, role: UserRole, actor_id: UUID | None,
    ) -> UserResponse:
        user = await self.repository.create(
            username=username,
            password_hash=hashed_password,
            role=role,
        )

        if user is None:
            raise UsernameTakenError(
                "Username is already in use"
            )
        self.audit_service.record(
            AuditAction.USER_CREATED,
            actor_id=actor_id,
            target_user_id=user.id,
            details=AuditDetails(username=user.username, role=user.role, is_active=user.is_active),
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
        *,
        actor_id: UUID | None = None,
    ) -> UserResponse:
        try:
            async with self.repository.session.begin():
                user = await self.repository.lock_actor_and_target(actor_id or user_id, user_id)
                if user is None:
                    raise UserNotFoundError("User not found")
                if user.username != data.username:
                    previous_username = user.username
                    user.username = data.username
                    await self.repository.save_changes(user)
                    self.audit_service.record(
                        AuditAction.USER_RENAMED,
                        actor_id=actor_id,
                        target_user_id=user.id,
                        details=AuditDetails(previous_username=previous_username, username=user.username),
                    )
                return UserResponse.model_validate(user)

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

    async def _lock_admin_target(
        self, *, actor_id: UUID, user_id: UUID, removes_admin: bool,
    ) -> User:
        admin_ids, user = await self.repository.lock_admins_and_target(user_id)
        if actor_id not in admin_ids:
            raise PermissionDeniedError()
        if user is None:
            raise UserNotFoundError("User not found")
        if removes_admin and admin_ids == {user_id}:
            raise LastActiveAdminError("At least one active administrator is required")
        return user

    async def change_role(
        self,
        *,
        actor_id: UUID,
        user_id: UUID,
        role: UserRole,
    ) -> UserResponse:
        async with self.repository.session.begin():
            user = await self._lock_admin_target(
                actor_id=actor_id, user_id=user_id, removes_admin=role != UserRole.ADMIN,
            )
            if user.role != role:
                previous_role = user.role
                user.role = role
                await self.repository.save_changes(user)
                self.audit_service.record(
                    AuditAction.ROLE_CHANGED,
                    actor_id=actor_id,
                    target_user_id=user.id,
                    details=AuditDetails(previous_role=previous_role, role=role),
                )

            return UserResponse.model_validate(user)

    async def change_status(
        self,
        *,
        actor_id: UUID,
        user_id: UUID,
        is_active: bool,
    ) -> UserResponse:
        async with self.repository.session.begin():
            user = await self._lock_admin_target(
                actor_id=actor_id, user_id=user_id, removes_admin=not is_active,
            )
            if user.is_active != is_active:
                previous_status = user.is_active
                user.is_active = is_active
                await self.repository.save_changes(user)
                revoked = await self.auth_repository.revoke_active_sessions(user_id)
                self.audit_service.record(
                    AuditAction.USER_ENABLED if is_active else AuditAction.USER_DISABLED,
                    actor_id=actor_id,
                    target_user_id=user.id,
                    details=AuditDetails(
                        previous_is_active=previous_status, is_active=is_active, revoked_sessions=revoked,
                    ),
                )

            return UserResponse.model_validate(user)
