from datetime import UTC, datetime
from uuid import uuid4

from logwarden.auth.exceptions import InvalidCredentialsError, InvalidTokenError
from logwarden.auth.models import AuthSession
from logwarden.auth.passwords import PasswordService
from logwarden.auth.repository import AuthRepository
from logwarden.auth.schemas import LoginRequest, RefreshRequest, TokenResponse
from logwarden.auth.tokens import TokenClaims, TokenService
from logwarden.users.models import User
from logwarden.users.repository import UserRepository
from logwarden.users.schemas import UserResponse


class AuthService:
    def __init__(
        self,
        user_repository: UserRepository,
        auth_repository: AuthRepository,
        password_service: PasswordService,
        token_service: TokenService,
    ):
        self.user_repository = user_repository
        self.auth_repository = auth_repository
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

    async def logout(self, token: str) -> None:
        claims = self.token_service.decode_access_token(token)
        async with self.auth_repository.session.begin():
            session, _ = await self._active_session(claims, lock=True)
            session.revoked_at = datetime.now(UTC)

    async def refresh(self, data: RefreshRequest) -> TokenResponse:
        claims = self.token_service.decode_refresh_token(data.refresh_token.get_secret_value())
        async with self.auth_repository.session.begin():
            session, _ = await self._active_session(claims, lock=True)
            if claims.jti == session.refresh_jti:
                session.refresh_jti = uuid4()
                session.refreshed_at = datetime.now(UTC)
                return self._issue_pair(session)

            session.revoked_at = datetime.now(UTC)

        raise InvalidTokenError()

    async def login(self, data: LoginRequest) -> TokenResponse:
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
            return self._issue_pair(session)
