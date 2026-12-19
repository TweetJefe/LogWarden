from logwarden.auth.exceptions import InvalidCredentialsError, InvalidTokenError
from logwarden.auth.passwords import PasswordService
from logwarden.auth.schemas import LoginRequest, TokenResponse
from logwarden.auth.tokens import TokenService
from logwarden.users.repository import UserRepository
from logwarden.users.schemas import UserResponse


class AuthService:
    def __init__(
        self,
        user_repository: UserRepository,
        password_service: PasswordService,
        token_service: TokenService,
    ):
        self.user_repository = user_repository
        self.password_service = password_service
        self.token_service = token_service

    async def get_current_user(self, token: str | None) -> UserResponse:
        if not token:
            raise InvalidTokenError()

        user_id = self.token_service.decode_access_token(token)
        async with self.user_repository.session.begin():
            user = await self.user_repository.get_by_id(user_id)
            if user is None or not user.is_active:
                raise InvalidTokenError()

            return UserResponse.model_validate(user)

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

            return TokenResponse(
                access_token=self.token_service.create_access_token(user_id=user.id),
                expires_in=self.token_service.expire_minutes * 60,
            )
