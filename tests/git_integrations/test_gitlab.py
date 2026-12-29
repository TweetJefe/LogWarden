from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from logwarden.core.config import Settings
from logwarden.git_integrations.contracts import GitRepositoryQuery
from logwarden.git_integrations.credentials import GitCredentials, GitCredentialService
from logwarden.git_integrations.enums import GitProviderErrorCode, GitProviderType, RepositoryVisibility
from logwarden.git_integrations.exceptions import GitProviderError
from logwarden.git_integrations.gitlab import GitLabProvider
from logwarden.git_integrations.providers import open_git_provider
from logwarden.git_integrations.schemas import GitConnectionResponse, GitTokenUpdate

pytestmark = pytest.mark.anyio
TOKEN = "gitlab-test-credential"
PROJECT = {
    "id": 42, "path_with_namespace": "team/platform/payments", "default_branch": "release/main",
    "visibility": "internal", "http_url_to_repo": "https://ignored.invalid/payments.git",
}


def credentials(**changes):
    now = datetime.now(UTC)
    connection = GitConnectionResponse(
        id=uuid4(), name="Team", provider_type=GitProviderType.GITLAB, base_url="https://gitlab.com",
        is_enabled=True, has_token=True, created_at=now, updated_at=now,
    )
    return GitCredentials(connection=connection.model_copy(update=changes), token=SecretStr(TOKEN))


@asynccontextmanager
async def adapter(respond, **changes):
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond), follow_redirects=True) as client:
        yield GitLabProvider(credentials(**changes), client=client)
        assert "private-token" not in client.headers


async def test_registered_provider_uses_saved_instance_and_credentials(repository, connections, admin, key, monkeypatch):
    _, connection_id = connections
    settings = Settings(_env_file=None, database_url="unused", provider_encryption_key=key)
    await GitCredentialService(repository, key).update_token(
        connection_id, GitTokenUpdate(token=SecretStr(TOKEN)), actor=admin,
    )

    async def send(self, request):
        assert not repository.session.in_transaction()
        assert request.method == "GET" and str(request.url) == "https://git.example.org/gitlab/api/v4/user"
        assert request.headers.get_list("private-token") == [TOKEN]
        assert "authorization" not in request.headers and not request.content
        return httpx.Response(200, json={"id": 7, "username": "alice", "email": "unused@example.org"})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    async with open_git_provider(repository, connection_id, settings) as provider:
        assert isinstance(provider, GitLabProvider)
        account = await provider.check_connection()
        assert account.model_dump() == {"external_id": 7, "login": "alice"}
        assert TOKEN not in repr(provider)


@pytest.mark.parametrize("changes", [
    {"provider_type": GitProviderType.GITHUB}, {"is_enabled": False}, {"has_token": False},
    {"base_url": "http://git.example.org"}, {"base_url": "https://user@git.example.org"},
    {"base_url": "https://git.example.org/path?query=1"},
])
async def test_rejects_invalid_connection_before_http(changes):
    with pytest.raises(GitProviderError):
        async with adapter(lambda request: pytest.fail(), **changes):
            pytest.fail("Invalid connection accepted")


async def test_search_member_projects_in_nested_namespaces_on_custom_instance():
    def respond(request):
        assert str(request.url.copy_with(query=None)) == "https://git.example.org:8443/Team/gitlab/api/v4/projects"
        assert request.headers["private-token"] == TOKEN
        assert dict(request.url.params) == {
            "membership": "true", "page": "3", "per_page": "2", "order_by": "id", "sort": "asc",
            "search": "team + app&sort=desc", "search_namespaces": "true",
        }
        empty = {"id": 43, "path_with_namespace": "team/empty", "default_branch": None, "visibility": "private"}
        return httpx.Response(200, headers={"X-Next-Page": "4"}, json=[PROJECT, empty])

    async with adapter(respond, base_url="https://git.example.org:8443/Team/gitlab/") as provider:
        result = await provider.list_repositories(GitRepositoryQuery(page=3, per_page=2, search="team + app&sort=desc"))
    assert result.has_more
    first, second = result.items
    assert first.external_id == 42 and first.full_path == "team/platform/payments"
    assert first.default_branch == "release/main" and first.visibility is RepositoryVisibility.INTERNAL
    assert second.default_branch is None and second.visibility is RepositoryVisibility.PRIVATE
    assert "ignored.invalid" not in result.model_dump_json()


@pytest.mark.parametrize(("headers", "more"), [
    ({}, False), ({"X-Next-Page": ""}, False), ({"X-Next-Page": "2"}, True),
    ({"Link": '<https://other.invalid/>; rel="next"'}, True),
])
async def test_cloud_pagination_does_not_follow_links(headers, more):
    def respond(request):
        assert request.url.host == "gitlab.com" and request.url.path == "/api/v4/projects"
        assert dict(request.url.params) == {"membership": "true", "page": "1", "per_page": "1",
                                           "order_by": "id", "sort": "asc"}
        return httpx.Response(200, headers=headers, json=[PROJECT])

    async with adapter(respond) as provider:
        result = await provider.list_repositories(GitRepositoryQuery(per_page=1))
    assert result.has_more is more


async def test_lookup_validates_numeric_id_and_accepts_renames():
    def respond(request):
        assert str(request.url) == "https://gitlab.com/api/v4/projects/42"
        return httpx.Response(200, json=PROJECT | {"path_with_namespace": "org/renamed", "visibility": "public"})

    async with adapter(respond) as provider:
        for invalid in (True, 0, "../user", 2**63):
            with pytest.raises(ValidationError):
                await provider.get_repository(invalid)
        repo = await provider.get_repository(42)
    assert repo.full_path == "org/renamed" and repo.visibility is RepositoryVisibility.PUBLIC


@pytest.mark.parametrize("changes", [
    {"id": 43}, {"id": "42"}, {"path_with_namespace": "group/../app"}, {"path_with_namespace": "team/" + TOKEN},
    {"visibility": "unknown"}, {"default_branch": TOKEN},
])
async def test_rejects_mismatched_or_invalid_project(changes):
    async with adapter(lambda request: httpx.Response(200, json=PROJECT | changes)) as provider:
        with pytest.raises(GitProviderError) as error:
            await provider.get_repository(42)
    assert error.value.code is GitProviderErrorCode.INVALID_RESPONSE and TOKEN not in str(error.value)


@pytest.mark.parametrize(("body", "next_page"), [
    ([], "2"), ([PROJECT], "1"), ([PROJECT], "3"), ([PROJECT], "bad"), ([PROJECT, PROJECT], ""), ({}, ""),
])
async def test_invalid_page(body, next_page):
    async with adapter(lambda request: httpx.Response(200, headers={"X-Next-Page": next_page}, json=body)) as provider:
        with pytest.raises(GitProviderError) as error:
            await provider.list_repositories(GitRepositoryQuery())
    assert error.value.code is GitProviderErrorCode.INVALID_RESPONSE


@pytest.mark.parametrize(("status", "code"), [
    (401, "invalid_credentials"), (403, "forbidden"), (404, "not_found"), (429, "rate_limited"),
    (503, "unavailable"), (504, "timeout"), (302, "invalid_response"), (200, "invalid_response"),
])
async def test_errors_and_reflected_credentials_never_escape_or_redirect(status, code):
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(status, headers={"Location": "https://other.invalid/"}, json={"id": 3, "username": TOKEN})

    async with adapter(respond) as provider:
        with pytest.raises(GitProviderError) as error:
            await provider.check_connection()
    assert error.value.code.value == code and TOKEN not in str(error.value)
    assert len(calls) == 1
