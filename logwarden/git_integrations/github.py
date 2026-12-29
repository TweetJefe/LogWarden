import asyncio

import httpx

from logwarden.git_integrations.contracts import MAX_PAGE_SIZE, GitRepositoryPage, GitRepositoryQuery
from logwarden.git_integrations.enums import GitProviderErrorCode, GitProviderType
from logwarden.git_integrations.exceptions import GitProviderError
from logwarden.git_integrations.rest import GitRestProvider, _body
from logwarden.git_integrations.schemas import GitRepositoryMetadata

API_ROOT = "https://api.github.com"
API_VERSION = "2026-03-10"
MAX_SEARCH_PAGES = 10
SEARCH_TIMEOUT_SECONDS = 20


class GitHubProvider(GitRestProvider):
    provider_type = GitProviderType.GITHUB
    login_field = "login"
    path_field = "full_name"
    repository_endpoint = "/repositories"

    def _api_root(self, base_url: str) -> str:
        return API_ROOT

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token.get_secret_value()}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": API_VERSION,
        }

    async def _error_code(self, response: httpx.Response) -> GitProviderErrorCode:
        if response.status_code != 403:
            return await super()._error_code(response)
        if response.headers.get("x-ratelimit-remaining") == "0" or "retry-after" in response.headers:
            return GitProviderErrorCode.RATE_LIMITED
        if b"rate limit" in (await _body(response)).lower():
            return GitProviderErrorCode.RATE_LIMITED
        return GitProviderErrorCode.FORBIDDEN

    def _repository(self, data: object) -> GitRepositoryMetadata:
        repo = super()._repository(data)
        if repo.full_path.count("/") != 1:
            raise GitProviderError(GitProviderErrorCode.INVALID_RESPONSE)
        return repo

    async def _page(self, page: int, per_page: int) -> GitRepositoryPage:
        return await self._repository_page("/user/repos", page, per_page, {"sort": "full_name", "direction": "asc"})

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
