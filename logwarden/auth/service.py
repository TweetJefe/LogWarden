from logwarden.auth.exceptions import InvalidCredentialsError
from logwarden.auth.passwords import PasswordService
from logwarden.auth.schemas import LoginRequest, TokenResponse
from logwarden.auth.tokens import TokenService
from logwarden.users.repository import UserRepository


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

    async def login(self, data: LoginRequest) -> TokenResponse:
        async with self.user_repository.session.begin():
            user = await self.user_repository.get_by_username(data.username)

        # Verify even for unknown users, without holding a database connection.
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
            # A rename, password change or deactivation may have happened during verification.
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
