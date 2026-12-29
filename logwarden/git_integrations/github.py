import asyncio
import json
from typing import ClassVar

import httpx
from pydantic import TypeAdapter, ValidationError

from logwarden.git_integrations.contracts import MAX_PAGE_SIZE, GitAccount, GitRepositoryPage, GitRepositoryQuery
from logwarden.git_integrations.credentials import GitCredentials
from logwarden.git_integrations.enums import GitProviderErrorCode, GitProviderType
from logwarden.git_integrations.exceptions import GitProviderError
from logwarden.git_integrations.schemas import GitExternalId, GitRepositoryMetadata, GitTokenUpdate

API_ROOT = "https://api.github.com"
API_VERSION = "2026-03-10"
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_SEARCH_PAGES = 10
SEARCH_TIMEOUT_SECONDS = 20
EXTERNAL_ID = TypeAdapter(GitExternalId)


async def _body(response: httpx.Response) -> bytearray:
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise GitProviderError(GitProviderErrorCode.INVALID_RESPONSE)
    data = bytearray()
    async for chunk in response.aiter_bytes():
        if len(data) + len(chunk) > MAX_RESPONSE_BYTES:
            raise GitProviderError(GitProviderErrorCode.INVALID_RESPONSE)
        data.extend(chunk)
    return data


async def _error_code(response: httpx.Response) -> GitProviderErrorCode:
    status = response.status_code
    if status == 401:
        return GitProviderErrorCode.INVALID_CREDENTIALS
    if status == 404:
        return GitProviderErrorCode.NOT_FOUND
    if status == 429:
        return GitProviderErrorCode.RATE_LIMITED
    if status == 403:
        if response.headers.get("x-ratelimit-remaining") == "0" or "retry-after" in response.headers:
            return GitProviderErrorCode.RATE_LIMITED
        if b"rate limit" in (await _body(response)).lower():
            return GitProviderErrorCode.RATE_LIMITED
        return GitProviderErrorCode.FORBIDDEN
    if status in (408, 504):
        return GitProviderErrorCode.TIMEOUT
    if status >= 500:
        return GitProviderErrorCode.UNAVAILABLE
    return GitProviderErrorCode.INVALID_RESPONSE


class GitHubProvider:
    provider_type: ClassVar[GitProviderType] = GitProviderType.GITHUB

    def __init__(self, credentials: GitCredentials, *, client: httpx.AsyncClient):
        connection = credentials.connection
        if connection.provider_type != self.provider_type or connection.base_url != "https://github.com":
            raise GitProviderError(GitProviderErrorCode.UNSUPPORTED_PROVIDER)
        if not connection.is_enabled or not connection.has_token:
            raise GitProviderError(GitProviderErrorCode.INVALID_CREDENTIALS)
        try:
            GitTokenUpdate(token=credentials.token)
        except ValidationError:
            raise GitProviderError(GitProviderErrorCode.INVALID_CREDENTIALS) from None
        self._token = credentials.token
        self._client = client

    async def _get(self, path: str, *, params: dict[str, str | int] | None = None) -> tuple[object, bool]:
        headers = {
            "Authorization": f"Bearer {self._token.get_secret_value()}",
            "Accept": "application/vnd.github+json",
            "Accept-Encoding": "identity",
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": "LogWarden",
        }
        try:
            async with asyncio.timeout(10):
                async with self._client.stream(
                    "GET", API_ROOT + path, params=params, headers=headers, follow_redirects=False, auth=None,
                ) as response:
                    if response.status_code != 200:
                        raise GitProviderError(await _error_code(response))
                    payload = json.loads(await _body(response))
                    return payload, "next" in response.links
        except (httpx.TimeoutException, TimeoutError):
            raise GitProviderError(GitProviderErrorCode.TIMEOUT) from None
        except (ValueError, RecursionError, httpx.DecodingError):
            raise GitProviderError(GitProviderErrorCode.INVALID_RESPONSE) from None
        except httpx.HTTPError:
            raise GitProviderError(GitProviderErrorCode.UNAVAILABLE) from None

    def _check_fields(self, *fields: str) -> None:
        if any(self._token.get_secret_value() in value for value in fields):
            raise GitProviderError(GitProviderErrorCode.INVALID_RESPONSE)

    async def check_connection(self) -> GitAccount:
        data, _ = await self._get("/user")
        if not isinstance(data, dict):
            raise GitProviderError(GitProviderErrorCode.INVALID_RESPONSE)
        try:
            account = GitAccount(external_id=data["id"], login=data["login"])
        except (KeyError, ValidationError):
            raise GitProviderError(GitProviderErrorCode.INVALID_RESPONSE) from None
        self._check_fields(account.login)
        return account

    def _repository(self, data: object) -> GitRepositoryMetadata:
        if not isinstance(data, dict):
            raise GitProviderError(GitProviderErrorCode.INVALID_RESPONSE)
        try:
            repo = GitRepositoryMetadata(
                external_id=data["id"], full_path=data["full_name"],
                default_branch=data.get("default_branch"), visibility=data["visibility"],
            )
        except (KeyError, ValidationError):
            raise GitProviderError(GitProviderErrorCode.INVALID_RESPONSE) from None
        if repo.full_path.count("/") != 1:
            raise GitProviderError(GitProviderErrorCode.INVALID_RESPONSE)
        self._check_fields(repo.full_path, repo.default_branch or "")
        return repo

    async def get_repository(self, external_id: GitExternalId) -> GitRepositoryMetadata:
        key = EXTERNAL_ID.validate_python(external_id)
        data, _ = await self._get(f"/repositories/{key}")
        repo = self._repository(data)
        if repo.external_id != key:
            raise GitProviderError(GitProviderErrorCode.INVALID_RESPONSE)
        return repo

    async def _page(self, page: int, per_page: int) -> GitRepositoryPage:
        data, more = await self._get("/user/repos", params={
            "page": page, "per_page": per_page, "sort": "full_name", "direction": "asc",
        })
        if not isinstance(data, list) or len(data) > per_page or (more and not data):
            raise GitProviderError(GitProviderErrorCode.INVALID_RESPONSE)
        try:
            return GitRepositoryPage(items=tuple(self._repository(row) for row in data), has_more=more)
        except ValidationError:
            raise GitProviderError(GitProviderErrorCode.INVALID_RESPONSE) from None

    async def list_repositories(self, query: GitRepositoryQuery) -> GitRepositoryPage:
        if query.search is None:
            return await self._page(query.page, query.per_page)

        try:
            async with asyncio.timeout(SEARCH_TIMEOUT_SECONDS):
                return await self._search(query.search.casefold(), query.page, query.per_page)
        except TimeoutError:
            raise GitProviderError(GitProviderErrorCode.TIMEOUT) from None

    async def _search(self, term: str, page: int, per_page: int) -> GitRepositoryPage:
        offset = (page - 1) * per_page
        seen: set[int] = set()
        items = []
        for number in range(1, MAX_SEARCH_PAGES + 1):
            batch = await self._page(number, MAX_PAGE_SIZE)
            for repo in batch.items:
                if term not in repo.full_path.casefold() or repo.external_id in seen:
                    continue
                seen.add(repo.external_id)
                if len(seen) <= offset:
                    continue
                if len(items) == per_page:
                    return GitRepositoryPage(items=tuple(items), has_more=True)
                items.append(repo)
            if not batch.has_more:
                return GitRepositoryPage(items=tuple(items), has_more=False)
        raise GitProviderError(GitProviderErrorCode.UNAVAILABLE)
