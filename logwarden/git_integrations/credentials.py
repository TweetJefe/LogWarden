from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from logwarden.auth.audit import audit
from logwarden.auth.exceptions import PermissionDeniedError
from logwarden.auth.permissions import Permission, check_permission
from logwarden.core.secrets import SecretStorageError, decrypt_secret, encrypt_secret, secret_context
from logwarden.git_integrations.exceptions import GitConnectionNotFoundError, GitCredentialError
from logwarden.git_integrations.models import GitConnection
from logwarden.git_integrations.repository import GitConnectionRepository
from logwarden.git_integrations.schemas import GitConnectionResponse, GitTokenUpdate
from logwarden.users.schemas import UserResponse


class GitCredentials(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    connection: GitConnectionResponse
    token: SecretStr = Field(exclude=True, repr=False)


def _settings(connection: GitConnection) -> GitConnectionResponse:
    try:
        return GitConnectionResponse.model_validate(connection)
    except ValidationError:
        raise GitCredentialError("Invalid Git connection settings") from None


def _context(connection: GitConnectionResponse) -> bytes:
    return secret_context(b"logwarden.git.access-token", connection.id, connection.provider_type, connection.base_url)


async def resolve_git_credentials(
    repository: GitConnectionRepository, connection_id: UUID, master_key: SecretStr | None,
) -> GitCredentials:
    async with repository.session.begin():
        stored = await repository.credentials(connection_id)
        if stored is None:
            raise GitCredentialError("No active Git connection with a stored token")
        connection, encrypted = stored
        settings = _settings(connection)
    try:
        token = decrypt_secret(master_key, encrypted, _context(settings))
    except SecretStorageError:
        raise GitCredentialError("Cannot decrypt stored Git token") from None
    return GitCredentials(connection=settings, token=token)


class GitCredentialService:
    def __init__(self, repository: GitConnectionRepository, master_key: SecretStr | None):
        self.repository = repository
        self.master_key = master_key

    async def update_token(
        self, connection_id: UUID, data: GitTokenUpdate, *, actor: UserResponse,
    ) -> GitConnectionResponse:
        if not actor.is_active:
            raise PermissionDeniedError()
        check_permission(actor.role, Permission.GIT_CONNECTION_MANAGE)
        async with self.repository.session.begin():
            connection = await self.repository.get(connection_id, lock=True)
            if connection is None:
                raise GitConnectionNotFoundError("Git connection not found")
            encrypted = None
            if data.token is not None:
                try:
                    encrypted = encrypt_secret(self.master_key, data.token, _context(_settings(connection)))
                except SecretStorageError:
                    raise GitCredentialError("Check PROVIDER_ENCRYPTION_KEY on the server") from None
            await self.repository.store_encrypted_token(connection, encrypted)
            result = _settings(connection)
        event = "git.token.cleared" if data.token is None else "git.token.updated"
        audit(event, user_id=actor.id, git_connection_id=connection_id)
        return result
