from typing import ClassVar

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import update

from logwarden.git_integrations.contracts import GitAccount, GitProvider, GitRepositoryPage, GitRepositoryQuery
from logwarden.git_integrations.credentials import GitCredentials, GitCredentialService
from logwarden.git_integrations.enums import GitProviderErrorCode, GitProviderType, RepositoryVisibility
from logwarden.git_integrations.exceptions import GitCredentialError, GitProviderError
from logwarden.git_integrations.factory import GitProviderFactory
from logwarden.git_integrations.models import GitConnection
from logwarden.git_integrations.schemas import GitRepositoryMetadata, GitTokenUpdate

pytestmark = pytest.mark.anyio


class FakeProvider:
    provider_type: ClassVar[GitProviderType] = GitProviderType.GITHUB

    def __init__(self, credentials: GitCredentials, *, client: httpx.AsyncClient):
        self.credentials = credentials
        self.client = client

    async def check_connection(self) -> GitAccount:
        return GitAccount(external_id=10, login="developer")

    async def list_repositories(self, query: GitRepositoryQuery) -> GitRepositoryPage:
        return GitRepositoryPage(items=(await self.get_repository(25),), has_more=False)

    async def get_repository(self, external_id: int) -> GitRepositoryMetadata:
        if external_id != 25:
            raise GitProviderError(GitProviderErrorCode.NOT_FOUND)
        return GitRepositoryMetadata(
            external_id=external_id, full_path="team/payments", visibility=RepositoryVisibility.PRIVATE,
        )


class FakeGitLab(FakeProvider):
    provider_type = GitProviderType.GITLAB


def test_registration_rejects_invalid_types_and_duplicate_adapters():
    class InvalidKind(FakeProvider):
        provider_type = "github"

    class Incomplete(GitProvider):
        provider_type = GitProviderType.GITHUB

    class Synchronous(FakeProvider):
        def check_connection(self):
            return GitAccount(external_id=10, login="developer")

    with pytest.raises(ValueError, match="Invalid Git provider type"):
        GitProviderFactory([InvalidKind])
    with pytest.raises(TypeError, match="asynchronous"):
        GitProviderFactory([Incomplete])
    with pytest.raises(TypeError, match="asynchronous"):
        GitProviderFactory([Synchronous])
    with pytest.raises(ValueError, match="Duplicate"):
        GitProviderFactory([FakeProvider, FakeProvider])


@pytest.mark.parametrize(("index", "adapter", "endpoint"), [
    (0, FakeProvider, "https://github.com"),
    (1, FakeGitLab, "https://git.example.org/gitlab"),
])
async def test_connect_dispatches_after_releasing_database_transaction(
    repository, connections, admin, key, index, adapter, endpoint,
):
    factory = GitProviderFactory([FakeGitLab, FakeProvider])
    service = GitCredentialService(repository, key)
    connection_id = connections[index]
    for value in ("initial", "replacement"):
        token = SecretStr(value)
        await service.update_token(connection_id, GitTokenUpdate(token=token), actor=admin)
        async with factory.connect(repository, connection_id, key) as provider:
            assert not repository.session.in_transaction()
            assert type(provider) is adapter
            assert provider.credentials.connection.id == connection_id
            assert provider.credentials.connection.base_url == endpoint
            assert provider.credentials.token == token
            assert not provider.client.is_closed and not provider.client.follow_redirects
            assert "authorization" not in provider.client.headers
            assert (await provider.check_connection()).login == "developer"
            page = await provider.list_repositories(GitRepositoryQuery())
            assert page.items == (await provider.get_repository(25),)
        assert provider.client.is_closed


async def test_provider_error_preserves_code_and_closes_http_client(repository, connections, admin, key):
    connection_id, _ = connections
    await GitCredentialService(repository, key).update_token(
        connection_id, GitTokenUpdate(token=SecretStr("private-test-token")), actor=admin,
    )
    with pytest.raises(GitProviderError) as error:
        async with GitProviderFactory([FakeProvider]).connect(repository, connection_id, key) as provider:
            await provider.get_repository(999)
    assert error.value.code is GitProviderErrorCode.NOT_FOUND
    assert str(error.value) == "not_found"
    assert provider.client.is_closed


async def test_missing_adapter_never_falls_back_to_another_provider(repository, connections, admin, key):
    _, gitlab = connections
    await GitCredentialService(repository, key).update_token(
        gitlab, GitTokenUpdate(token=SecretStr("private-test-token")), actor=admin,
    )
    with pytest.raises(GitProviderError) as error:
        async with GitProviderFactory([FakeProvider]).connect(repository, gitlab, key):
            pytest.fail("A GitLab connection must never be routed to GitHub")
    assert error.value.code is GitProviderErrorCode.UNSUPPORTED_PROVIDER


async def test_no_adapter_access_after_disabling_or_clearing_credentials(repository, connections, admin, key):
    connection_id, _ = connections
    factory = GitProviderFactory([FakeProvider])
    service = GitCredentialService(repository, key)
    await service.update_token(connection_id, GitTokenUpdate(token=SecretStr("initial")), actor=admin)
    async with repository.session.begin():
        await repository.session.execute(
            update(GitConnection).where(GitConnection.id == connection_id).values(is_enabled=False)
        )
    with pytest.raises(GitCredentialError):
        async with factory.connect(repository, connection_id, key):
            pytest.fail("Disabled connection used")
    await service.update_token(connection_id, GitTokenUpdate(token=None), actor=admin)
    async with repository.session.begin():
        await repository.session.execute(
            update(GitConnection).where(GitConnection.id == connection_id).values(is_enabled=True)
        )
    with pytest.raises(GitCredentialError):
        async with factory.connect(repository, connection_id, key):
            pytest.fail("Cleared token used")
