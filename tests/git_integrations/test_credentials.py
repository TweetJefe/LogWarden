import base64
import logging
import os
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy import inspect, select, update
from sqlalchemy.exc import InvalidRequestError

from logwarden.auth.exceptions import PermissionDeniedError
from logwarden.git_integrations.credentials import GitCredentialService, resolve_git_credentials
from logwarden.git_integrations.exceptions import GitConnectionNotFoundError, GitCredentialError
from logwarden.git_integrations.models import GitConnection
from logwarden.git_integrations.repository import GitConnectionRepository
from logwarden.git_integrations.schemas import GitTokenUpdate
from logwarden.users.enums import UserRole
from logwarden.users.schemas import UserResponse

pytestmark = pytest.mark.anyio
TOKEN = SecretStr("test-git-token")
REPLACEMENT = SecretStr("replacement-test-token")


@pytest.fixture
def key():
    return SecretStr(base64.urlsafe_b64encode(os.urandom(32)).decode("ascii"))


@pytest.fixture
def admin():
    now = datetime.now(UTC)
    return UserResponse(
        id=uuid4(), username="admin", role=UserRole.ADMIN, is_active=True,
        created_at=now, updated_at=now, last_login_at=None,
    )


@pytest.fixture
def repository(session, connections):
    return GitConnectionRepository(session)


@pytest.mark.parametrize("data", [
    {}, {"token": ""}, {"token": " "}, {"token": "a b"}, {"token": "private-token\n"},
    {"token": "x" * 4097}, {"token": "a\tb"}, {"token": "t\u00f6k\u00e9n"}, {"token": None, "is_enabled": True},
])
def test_token_changes_are_explicit_and_never_echo_invalid_input(data):
    with pytest.raises(ValidationError) as error:
        GitTokenUpdate.model_validate(data)
    assert "private-token" not in str(error.value)


@pytest.mark.parametrize("index", [0, 1], ids=["github", "gitlab"])
async def test_store_rotate_clear_and_audit(repository, connections, admin, key, index, caplog):
    caplog.set_level(logging.INFO, logger="uvicorn.error.logwarden.auth")
    service = GitCredentialService(repository, key)
    connection_id = connections[index]
    change = GitTokenUpdate(token=TOKEN)
    assert change.model_dump() == {}
    saved = await service.update_token(connection_id, change, actor=admin)
    assert saved.has_token and saved.id == connection_id
    async with repository.session.begin():
        row = await repository.get(connection_id)
        assert row.has_token and "encrypted_token" in inspect(row).unloaded
        with pytest.raises(InvalidRequestError):
            _ = row.encrypted_token
        _, first = await repository.credentials(connection_id)
        assert TOKEN.get_secret_value().encode() not in first
        assert key.get_secret_value().encode() not in first

    credentials = await resolve_git_credentials(repository, connection_id, key)
    assert credentials.token == TOKEN and credentials.connection == saved
    assert not repository.session.in_transaction()
    assert "token" not in credentials.model_dump()
    await service.update_token(connection_id, change, actor=admin)
    async with repository.session.begin():
        _, second = await repository.credentials(connection_id)
        assert second != first
    await service.update_token(connection_id, GitTokenUpdate(token=REPLACEMENT), actor=admin)
    assert (await resolve_git_credentials(repository, connection_id, key)).token == REPLACEMENT

    without_key = GitCredentialService(repository, None)
    cleared = await without_key.update_token(connection_id, GitTokenUpdate(token=None), actor=admin)
    assert not cleared.has_token
    async with repository.session.begin():
        stored = select(GitConnection.encrypted_token).where(GitConnection.id == connection_id)
        assert (await repository.session.execute(stored)).scalar_one() is None
    with pytest.raises(GitCredentialError):
        await resolve_git_credentials(repository, connection_id, key)

    assert "git.token.updated" in caplog.text and "git.token.cleared" in caplog.text
    assert str(admin.id) in caplog.text and str(connection_id) in caplog.text
    output = caplog.text + repr(change) + repr(credentials) + saved.model_dump_json() + credentials.model_dump_json()
    for secret in (TOKEN, REPLACEMENT, key):
        assert secret.get_secret_value() not in output


@pytest.mark.parametrize(("role", "active"), [
    (UserRole.ENGINEER, True), (UserRole.VIEWER, True), (UserRole.ADMIN, False),
])
async def test_token_management_requires_active_admin(repository, connections, admin, key, role, active):
    service = GitCredentialService(repository, key)
    actor = admin.model_copy(update={"role": role, "is_active": active})
    for token in (TOKEN, None):
        with pytest.raises(PermissionDeniedError):
            await service.update_token(connections[0], GitTokenUpdate(token=token), actor=actor)
    assert not repository.session.in_transaction()


async def test_failed_rotation_keeps_previous_token(repository, connections, admin, key):
    connection_id, _ = connections
    service = GitCredentialService(repository, key)
    with pytest.raises(GitConnectionNotFoundError):
        await service.update_token(uuid4(), GitTokenUpdate(token=TOKEN), actor=admin)
    await service.update_token(connection_id, GitTokenUpdate(token=TOKEN), actor=admin)
    for invalid in (None, SecretStr("invalid")):
        with pytest.raises(GitCredentialError):
            await GitCredentialService(repository, invalid).update_token(
                connection_id, GitTokenUpdate(token=REPLACEMENT), actor=admin,
            )
    with pytest.raises(GitCredentialError, match="Cannot decrypt"):
        await resolve_git_credentials(repository, connection_id, SecretStr(base64.b64encode(bytes(32)).decode()))
    assert not repository.session.in_transaction()
    assert (await resolve_git_credentials(repository, connection_id, key)).token == TOKEN


async def test_credentials_cannot_follow_a_different_connection_or_endpoint(repository, connections, admin, key):
    first, second = connections
    service = GitCredentialService(repository, key)
    await service.update_token(first, GitTokenUpdate(token=TOKEN), actor=admin)
    async with repository.session.begin():
        _, encrypted = await repository.credentials(first)
        await repository.session.execute(update(GitConnection).where(GitConnection.id == second).values(
            provider_type="github", base_url="https://github.com", encrypted_token=encrypted,
        ))
    with pytest.raises(GitCredentialError, match="Cannot decrypt"):
        await resolve_git_credentials(repository, second, key)

    async def patch(**changes):
        async with repository.session.begin():
            await repository.session.execute(update(GitConnection).where(GitConnection.id == first).values(**changes))

    await patch(name="Renamed")
    assert (await resolve_git_credentials(repository, first, key)).token == TOKEN
    await patch(is_enabled=False)
    with pytest.raises(GitCredentialError, match="No active"):
        await resolve_git_credentials(repository, first, key)
    await patch(is_enabled=True, provider_type="gitlab")
    with pytest.raises(GitCredentialError, match="Cannot decrypt"):
        await resolve_git_credentials(repository, first, key)
    await service.update_token(first, GitTokenUpdate(token=TOKEN), actor=admin)
    await patch(base_url="https://git.example.org/other")
    with pytest.raises(GitCredentialError, match="Cannot decrypt"):
        await resolve_git_credentials(repository, first, key)
