import httpx

from logwarden.git_integrations.contracts import GitRepositoryPage, GitRepositoryQuery
from logwarden.git_integrations.enums import GitProviderErrorCode, GitProviderType
from logwarden.git_integrations.exceptions import GitProviderError
from logwarden.git_integrations.rest import GitRestProvider


class GitLabProvider(GitRestProvider):
    provider_type = GitProviderType.GITLAB
    login_field = "username"
    path_field = "path_with_namespace"
    repository_endpoint = "/projects"

    def _api_root(self, base_url: str) -> str:
        return f"{base_url}/api/v4"

    def _headers(self) -> dict[str, str]:
        return {"PRIVATE-TOKEN": self._token.get_secret_value(), "Accept": "application/json"}

    def _has_more(self, response: httpx.Response, page: int) -> bool:
        next_page = response.headers.get("x-next-page")
        if next_page is None:
            return super()._has_more(response, page)
        if next_page and next_page != str(page + 1):
            raise GitProviderError(GitProviderErrorCode.INVALID_RESPONSE)
        return bool(next_page)

    async def list_repositories(self, query: GitRepositoryQuery) -> GitRepositoryPage:
        params: dict[str, str | int] = {"membership": "true", "order_by": "id", "sort": "asc"}
        if query.search is not None:
            params.update(search=query.search, search_namespaces="true")
        return await self._repository_page(self.repository_endpoint, query.page, query.per_page, params)
