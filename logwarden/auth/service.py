from datetime import UTC, datetime
from uuid import UUID, uuid4

from logwarden.audit.enums import AuditAction
from logwarden.audit.schemas import AuditDetails
from logwarden.audit.service import AuditService
from logwarden.auth.audit import audit
from logwarden.auth.exceptions import (
    InvalidCredentialsError,
    InvalidTokenError,
    LoginRateLimitError,
    PermissionDeniedError,
    SessionNotFoundError,
)
from logwarden.auth.limits import LoginLimiter, LoginScope
from logwarden.auth.models import AuthSession
from logwarden.auth.passwords import PasswordService
from logwarden.auth.permissions import Permission, check_permission
from logwarden.auth.repository import AuthRepository
from logwarden.auth.schemas import (
    LoginRequest,
    PasswordChange,
    RefreshRequest,
    SessionResponse,
    TokenResponse,
)
from logwarden.auth.tokens import TokenClaims, TokenService
from logwarden.users.exceptions import UserNotFoundError
from logwarden.users.models import User
from logwarden.users.repository import UserRepository
from logwarden.users.schemas import UserResponse


class AuthService:
    def __init__(
        self,
        user_repository: UserRepository,
        auth_repository: AuthRepository,
        audit_service: AuditService,
        login_limiter: LoginLimiter,
        password_service: PasswordService,
        token_service: TokenService,
    ):
        self.user_repository = user_repository
        self.auth_repository = auth_repository
        self.audit_service = audit_service
        self.login_limiter = login_limiter
        self.password_service = password_service
        self.token_service = token_service

    async def _active_session(
        self, claims: TokenClaims, *, lock: bool = False,
    ) -> tuple[AuthSession, User]:
        result = await self.auth_repository.get_session_user(
            claims.session_id, claims.user_id, lock=lock,
        )
        if result is None:
            raise InvalidTokenError()
        session, user = result
        if not user.is_active or session.revoked_at or session.expires_at <= datetime.now(UTC):
            raise InvalidTokenError()
        return session, user

    def _issue_pair(self, session: AuthSession) -> TokenResponse:
        return self.token_service.issue_pair(
            user_id=session.user_id,
            session_id=session.id,
            refresh_jti=session.refresh_jti,
            expires_at=session.expires_at,
        )

    async def get_current_user(self, token: str) -> UserResponse:
        claims = self.token_service.decode_access_token(token)
        async with self.auth_repository.session.begin():
            _, user = await self._active_session(claims)
            return UserResponse.model_validate(user)

    async def list_sessions(
        self, token: str, *, user_id: UUID | None, limit: int, offset: int,
    ) -> list[SessionResponse]:
        claims = self.token_service.decode_access_token(token)
        async with self.auth_repository.session.begin():
            _, actor = await self._active_session(claims)
            target_id = actor.id if user_id is None else user_id
            if user_id is not None:
                check_permission(actor.role, Permission.USER_SESSION_READ)
                target = await self.user_repository.get_by_id(user_id)
                if target is None:
                    raise UserNotFoundError("User not found")
                if not target.is_active:
                    return []

            sessions = await self.auth_repository.list_active_sessions(
                target_id, limit=limit, offset=offset,
            )
            return [
                SessionResponse(
                    id=session.id,
                    created_at=session.created_at,
                    refreshed_at=session.refreshed_at,
                    expires_at=session.expires_at,
                    is_current=session.id == claims.session_id,
                )
                for session in sessions
            ]

    async def revoke_sessions(
        self, token: str, *, user_id: UUID | None, session_id: UUID | None,
    ) -> None:
        claims = self.token_service.decode_access_token(token)
        target_id = claims.user_id if user_id is None else user_id
        async with self.auth_repository.session.begin():
            target = await self.user_repository.lock_actor_and_target(claims.user_id, target_id)
            _, actor = await self._active_session(claims, lock=True)
            if user_id is not None:
                check_permission(actor.role, Permission.USER_SESSION_REVOKE)
            if target is None:
                raise UserNotFoundError("User not found")

            if session_id is None:
                revoked = await self.auth_repository.revoke_active_sessions(target_id)
                action = AuditAction.SESSIONS_REVOKED
            else:
                if not target.is_active or not await self.auth_repository.revoke_active_session(
                    target_id, session_id,
                ):
                    raise SessionNotFoundError()
                revoked = 1
                action = AuditAction.SESSION_REVOKED

            if user_id is not None and revoked:
                self.audit_service.record(
                    action,
                    actor_id=actor.id,
                    target_user_id=target_id,
                    details=AuditDetails(revoked_sessions=revoked),
                )

        event = "auth.sessions.revoked" if session_id is None else "auth.session.revoked"
        audit(event, user_id=claims.user_id, target_user_id=target_id)

    async def logout(self, token: str) -> None:
        claims = self.token_service.decode_access_token(token)
        async with self.auth_repository.session.begin():
            session, _ = await self._active_session(claims, lock=True)
            session.revoked_at = datetime.now(UTC)
        audit("auth.logout", user_id=claims.user_id)

    async def refresh(self, data: RefreshRequest) -> TokenResponse:
        claims = self.token_service.decode_refresh_token(data.refresh_token.get_secret_value())
        async with self.auth_repository.session.begin():
            session, _ = await self._active_session(claims, lock=True)
            if claims.jti != session.refresh_jti:
                session.revoked_at = datetime.now(UTC)
                pair = None
            else:
                session.refresh_jti = uuid4()
                session.refreshed_at = datetime.now(UTC)
                pair = self._issue_pair(session)

        if pair is None:
            audit("auth.refresh.reuse", user_id=claims.user_id, warning=True)
            raise InvalidTokenError()
        audit("auth.refresh.success", user_id=claims.user_id)
        return pair

    async def change_password(
        self,
        token: str,
        data: PasswordChange,
        *,
        client_host: str,
        reset_user_id: UUID | None = None,
    ) -> None:
        claims = self.token_service.decode_access_token(token)
        target_id = reset_user_id if reset_user_id is not None else claims.user_id
        async with self.user_repository.session.begin():
            _, actor = await self._active_session(claims)
            if reset_user_id is not None:
                check_permission(actor.role, Permission.USER_RESET_PASSWORD)
                if actor.id == target_id:
                    raise PermissionDeniedError()
                if await self.user_repository.get_by_id(target_id) is None:
                    raise UserNotFoundError("User not found")
            current_hash = actor.password_hash
            scope = self.login_limiter.scope(client_host, actor.username)

        deadline = await self.login_limiter.reserve(scope)
        if not await self.password_service.verify_password(
            password=data.current_password.get_secret_value(),
            hashed_password=current_hash,
        ):
            audit("auth.password.failed", user_id=claims.user_id, warning=True)
            raise InvalidCredentialsError()

        new_hash = await self.password_service.hash_password(data.new_password.get_secret_value())
        async with self.user_repository.session.begin():
            target = await self.user_repository.lock_actor_and_target(claims.user_id, target_id)
            _, actor = await self._active_session(claims, lock=True)
            if actor.password_hash != current_hash:
                raise InvalidTokenError()
            if reset_user_id is not None:
                check_permission(actor.role, Permission.USER_RESET_PASSWORD)
            if target is None:
                raise UserNotFoundError("User not found")

            target.password_hash = new_hash
            await self.user_repository.save_changes(target)
            revoked = await self.auth_repository.revoke_active_sessions(target_id)
            if reset_user_id is not None:
                self.audit_service.record(
                    AuditAction.PASSWORD_RESET,
                    actor_id=actor.id,
                    target_user_id=target_id,
                    details=AuditDetails(revoked_sessions=revoked),
                )
            await self.login_limiter.record_success(scope, deadline)

        event = "auth.password.reset" if reset_user_id is not None else "auth.password.changed"
        audit(event, user_id=claims.user_id, target_user_id=target_id)

    async def login(self, data: LoginRequest, *, client_host: str) -> TokenResponse:
        scope = self.login_limiter.scope(client_host, data.username)
        try:
            deadline = await self.login_limiter.reserve(scope)
            pair, user_id = await self._authenticate(data, scope, deadline)
        except LoginRateLimitError:
            audit("auth.login.limited", scope=scope, warning=True)
            raise
        except InvalidCredentialsError:
            audit("auth.login.failed", scope=scope, warning=True)
            raise

        audit("auth.login.success", user_id=user_id, scope=scope)
        return pair

    async def _authenticate(
        self, data: LoginRequest, scope: LoginScope, deadline: datetime,
    ) -> tuple[TokenResponse, UUID]:
        async with self.user_repository.session.begin():
            user = await self.user_repository.get_by_username(data.username)

        password_hash = (
            user.password_hash if user is not None else self.password_service.dummy_hash
        )
        password_valid = await self.password_service.verify_password(
            password=data.password.get_secret_value(),
            hashed_password=password_hash,
        )
        if user is None or not password_valid or not user.is_active:
            raise InvalidCredentialsError()

        async with self.user_repository.session.begin():
            updated = await self.user_repository.record_login(
                user_id=user.id,
                username=data.username,
                password_hash=password_hash,
            )
            if not updated:
                raise InvalidCredentialsError()

            session = AuthSession(
                id=uuid4(),
                user_id=user.id,
                refresh_jti=uuid4(),
                expires_at=datetime.now(UTC).replace(microsecond=0) + self.token_service.session_lifetime,
            )
            self.auth_repository.add(session)
            await self.login_limiter.record_success(scope, deadline)
            return self._issue_pair(session), user.id
