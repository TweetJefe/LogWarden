import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from logwarden.core.config import Settings
from logwarden.git_integrations import github, rest
from logwarden.git_integrations.contracts import GitRepositoryQuery
from logwarden.git_integrations.credentials import GitCredentials, GitCredentialService
from logwarden.git_integrations.enums import GitProviderErrorCode, GitProviderType, RepositoryVisibility
from logwarden.git_integrations.exceptions import GitProviderError
from logwarden.git_integrations.github import GitHubProvider
from logwarden.git_integrations.providers import open_git_provider
from logwarden.git_integrations.schemas import GitConnectionResponse, GitTokenUpdate

pytestmark = pytest.mark.anyio
TOKEN = "github-test-credential"
NEXT = {"Link": '<https://api.github.com/user/repos?page=2>; rel="next"'}


def credentials(**changes):
    now = datetime.now(UTC)
    connection = GitConnectionResponse(
        id=uuid4(), name="Team", provider_type=GitProviderType.GITHUB, base_url="https://github.com",
        is_enabled=True, has_token=True, created_at=now, updated_at=now,
    )
    return GitCredentials(connection=connection.model_copy(update=changes), token=SecretStr(TOKEN))


@asynccontextmanager
async def adapter(respond):
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond), follow_redirects=True) as client:
        yield GitHubProvider(credentials(), client=client)
        assert "authorization" not in client.headers


def project(key, path, visibility="private"):
    return {
        "id": key, "full_name": path, "visibility": visibility, "default_branch": "release/main",
        "owner": {"login": "team"}, "description": "local fixture", "clone_url": "https://ignored.invalid",
    }


async def test_registered_provider_uses_latest_stored_token(repository, connections, admin, key, monkeypatch):
    connection_id, _ = connections
    settings = Settings(_env_file=None, database_url="unused", provider_encryption_key=key)
    service = GitCredentialService(repository, key)
    requests = []

    async def send(self, request):
        assert not repository.session.in_transaction()
        requests.append(request)
        return httpx.Response(200, json={"id": 13, "login": "octocat", "email": "unused@example.org"})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    for token in (TOKEN, "rotated-token"):
        await service.update_token(connection_id, GitTokenUpdate(token=SecretStr(token)), actor=admin)
        async with open_git_provider(repository, connection_id, settings) as provider:
            assert isinstance(provider, GitHubProvider)
            account = await provider.check_connection()
            assert account.model_dump() == {"external_id": 13, "login": "octocat"}
            assert token not in repr(provider)
        request = requests[-1]
        assert request.method == "GET" and str(request.url) == "https://api.github.com/user"
        assert request.headers.get_list("authorization") == ["Bearer " + token]
        assert request.headers["accept"] == "application/vnd.github+json"
        assert request.headers["x-github-api-version"] == "2026-03-10"
        assert request.headers["user-agent"] == "LogWarden"
        assert not request.content
    assert len(requests) == 2


@pytest.mark.parametrize("changes", [
    {"provider_type": GitProviderType.GITLAB}, {"base_url": "https://other.invalid"},
    {"is_enabled": False}, {"has_token": False},
])
async def test_rejects_mismatched_or_inactive_connection(changes):
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: pytest.fail())) as client:
        with pytest.raises(GitProviderError):
            GitHubProvider(credentials(**changes), client=client)


async def test_list_uses_requested_page_and_maps_only_repository_metadata():
    def respond(request):
        assert request.url.path == "/user/repos"
        assert dict(request.url.params) == {"page": "3", "per_page": "2", "sort": "full_name", "direction": "asc"}
        return httpx.Response(200, headers=NEXT, json=[
            project(12, "team/app"), project(17, "team/empty", "public") | {"default_branch": None},
        ])

    async with adapter(respond) as provider:
        result = await provider.list_repositories(GitRepositoryQuery(page=3, per_page=2))
    assert result.has_more
    first, second = result.items
    assert first.external_id == 12 and first.full_path == "team/app"
    assert first.default_branch == "release/main" and first.visibility is RepositoryVisibility.PRIVATE
    assert second.default_branch is None and second.visibility is RepositoryVisibility.PUBLIC
    assert "ignored.invalid" not in result.model_dump_json()


@pytest.mark.parametrize(("page", "expected", "more"), [(1, [1, 3], True), (2, [4], False), (3, [], False)])
async def test_search_filters_accessible_repositories_before_paging(page, expected, more):
    pages = []

    def respond(request):
        assert request.url.host == "api.github.com" and request.url.path == "/user/repos"
        assert "pay" not in str(request.url)
        index = int(request.url.params["page"])
        pages.append(index)
        if index == 1:
            return httpx.Response(200, headers={"Link": '<https://other.invalid/next>; rel="next"'}, json=[
                project(1, "Team/PAYments"), project(2, "team/docs"),
            ])
        return httpx.Response(200, json=[project(3, "team/payout"), project(4, "pay/service")])

    async with adapter(respond) as provider:
        result = await provider.list_repositories(GitRepositoryQuery(page=page, per_page=2, search="pay"))
    assert [item.external_id for item in result.items] == expected
    assert result.has_more is more and pages == [1, 2]


async def test_search_stops_after_first_extra_unique_match():
    pages = []

    def respond(request):
        pages.append(int(request.url.params["page"]))
        return httpx.Response(200, headers=NEXT, json=[
            project(1, "team/app"), project(len(pages) + 1, f"team/app-{len(pages)}"),
        ])

    async with adapter(respond) as provider:
        result = await provider.list_repositories(GitRepositoryQuery(search="team", per_page=2))
    assert [row.external_id for row in result.items] == [1, 2]
    assert result.has_more and pages == [1, 2]


async def test_search_has_a_shared_deadline(monkeypatch):
    monkeypatch.setattr(github, "SEARCH_TIMEOUT_SECONDS", 0)

    async def slow_response(request):
        await asyncio.sleep(0)
        return httpx.Response(200, json=[])

    async with adapter(slow_response) as provider:
        with pytest.raises(GitProviderError) as error:
            await provider.list_repositories(GitRepositoryQuery(search="app"))
    assert error.value.code is GitProviderErrorCode.TIMEOUT


async def test_search_limits_page_scans_and_never_claims_an_incomplete_result(monkeypatch):
    monkeypatch.setattr(github, "MAX_SEARCH_PAGES", 2)
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(200, headers=NEXT, json=[project(len(calls), "team/demo")])

    async with adapter(respond) as provider:
        with pytest.raises(GitProviderError) as error:
            await provider.list_repositories(GitRepositoryQuery(search="absent"))
    assert error.value.code is GitProviderErrorCode.UNAVAILABLE
    assert len(calls) == 2


async def test_get_by_stable_id_and_validate_before_http():
    def respond(request):
        assert str(request.url) == "https://api.github.com/repositories/3000000000"
        return httpx.Response(200, json=project(3000000000, "new-owner/renamed", "internal"))

    async with adapter(respond) as provider:
        for invalid in (True, 0, "../user", 2**63):
            with pytest.raises(ValidationError):
                await provider.get_repository(invalid)
        repo = await provider.get_repository(3000000000)
    assert repo.full_path == "new-owner/renamed" and repo.visibility is RepositoryVisibility.INTERNAL


@pytest.mark.parametrize("data", [
    None, [], {}, project(3, "team/wrong-id"), project(True, "team/app"), project(1, "team/sub/app"),
    project(1, "team/app", "other"), project(1, "team/" + TOKEN), project(1, "team/app") | {"default_branch": TOKEN},
])
async def test_rejects_invalid_or_unrelated_repository(data):
    async with adapter(lambda request: httpx.Response(200, json=data)) as provider:
        with pytest.raises(GitProviderError) as error:
            await provider.get_repository(1)
    assert error.value.code is GitProviderErrorCode.INVALID_RESPONSE
    assert TOKEN not in str(error.value)


@pytest.mark.parametrize("body", [
    {"items": []}, [None], [project(1, "team/app"), project(1, "team/duplicate")],
    [project(i, f"team/app{i}") for i in range(1, 4)],
])
async def test_invalid_page_is_not_silently_truncated(body):
    async with adapter(lambda request: httpx.Response(200, json=body)) as provider:
        with pytest.raises(GitProviderError) as error:
            await provider.list_repositories(GitRepositoryQuery(per_page=2))
    assert error.value.code is GitProviderErrorCode.INVALID_RESPONSE


@pytest.mark.parametrize(("status", "headers", "message", "code"), [
    (401, {}, "Bad credentials", "invalid_credentials"),
    (403, {}, "Resource not accessible", "forbidden"),
    (403, {"X-RateLimit-Remaining": "0"}, "", "rate_limited"),
    (403, {"Retry-After": "30"}, "", "rate_limited"),
    (403, {}, "You have exceeded a secondary rate limit", "rate_limited"),
    (404, {}, "Missing", "not_found"),
    (429, {}, "Please try later", "rate_limited"),
    (503, {}, "Unavailable", "unavailable"),
    (504, {}, "Timeout", "timeout"),
    (302, {"Location": "https://other.invalid/"}, "", "invalid_response"),
])
async def test_http_errors_are_sanitized_without_redirects_or_retries(status, headers, message, code):
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(status, headers=headers, json={"message": message + TOKEN})

    async with adapter(respond) as provider:
        with pytest.raises(GitProviderError) as error:
            await provider.check_connection()
    assert error.value.code.value == code and TOKEN not in str(error.value)
    assert len(calls) == 1


@pytest.mark.parametrize(("exc", "code"), [(httpx.ReadTimeout, "timeout"), (httpx.ConnectError, "unavailable")])
async def test_transport_errors_do_not_expose_provider_details(exc, code):
    def respond(request):
        raise exc(TOKEN, request=request)

    async with adapter(respond) as provider:
        with pytest.raises(GitProviderError) as error:
            await provider.check_connection()
    assert error.value.code.value == code and TOKEN not in str(error.value)


@pytest.mark.parametrize("body", [b"{}", b"null", b"<html>", b'{"login":"github-test-credential","id":9}'])
async def test_invalid_account_response(body):
    async with adapter(lambda request: httpx.Response(200, content=body)) as provider:
        with pytest.raises(GitProviderError) as error:
            await provider.check_connection()
    assert error.value.code is GitProviderErrorCode.INVALID_RESPONSE


async def test_response_size_is_bounded(monkeypatch):
    monkeypatch.setattr(rest, "MAX_RESPONSE_BYTES", 8)
    async with adapter(lambda request: httpx.Response(200, json={"id": 1, "login": "me"})) as provider:
        with pytest.raises(GitProviderError) as error:
            await provider.check_connection()
    assert error.value.code is GitProviderErrorCode.INVALID_RESPONSE
