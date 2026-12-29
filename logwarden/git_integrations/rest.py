import asyncio
import json
from abc import ABC, abstractmethod
from typing import ClassVar

import httpx
from pydantic import TypeAdapter, ValidationError

from logwarden.git_integrations.contracts import GitAccount, GitRepositoryPage
from logwarden.git_integrations.credentials import GitCredentials
from logwarden.git_integrations.enums import GitProviderErrorCode, GitProviderType
from logwarden.git_integrations.exceptions import GitProviderError
from logwarden.git_integrations.schemas import GitConnectionResponse, GitExternalId, GitRepositoryMetadata, GitTokenUpdate

MAX_RESPONSE_BYTES = 2 * 1024 * 1024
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


class GitRestProvider(ABC):
    provider_type: ClassVar[GitProviderType]
    login_field: ClassVar[str]
    path_field: ClassVar[str]
    repository_endpoint: ClassVar[str]

    def __init__(self, credentials: GitCredentials, *, client: httpx.AsyncClient):
        connection = credentials.connection
        if connection.provider_type != self.provider_type:
            raise GitProviderError(GitProviderErrorCode.UNSUPPORTED_PROVIDER)
        try:
            settings = GitConnectionResponse.model_validate(connection.model_dump())
        except ValidationError:
            raise GitProviderError(GitProviderErrorCode.UNSUPPORTED_PROVIDER) from None
        self._root = self._api_root(settings.base_url)
        if not connection.is_enabled or not connection.has_token:
            raise GitProviderError(GitProviderErrorCode.INVALID_CREDENTIALS)
        try:
            GitTokenUpdate(token=credentials.token)
        except ValidationError:
            raise GitProviderError(GitProviderErrorCode.INVALID_CREDENTIALS) from None
        self._token = credentials.token
        self._client = client

    @abstractmethod
    def _api_root(self, base_url: str) -> str: ...

    @abstractmethod
    def _headers(self) -> dict[str, str]: ...

    def _has_more(self, response: httpx.Response, page: int) -> bool:
        return "next" in response.links

    async def _error_code(self, response: httpx.Response) -> GitProviderErrorCode:
        status = response.status_code
        if status == 401:
            return GitProviderErrorCode.INVALID_CREDENTIALS
        if status == 404:
            return GitProviderErrorCode.NOT_FOUND
        if status == 429:
            return GitProviderErrorCode.RATE_LIMITED
        if status == 403:
            return GitProviderErrorCode.FORBIDDEN
        if status in (408, 504):
            return GitProviderErrorCode.TIMEOUT
        if status >= 500:
            return GitProviderErrorCode.UNAVAILABLE
        return GitProviderErrorCode.INVALID_RESPONSE

    async def _get(
        self, path: str, *, params: dict[str, str | int] | None = None, page: int | None = None,
    ) -> tuple[object, bool]:
        headers = {"Accept-Encoding": "identity", "User-Agent": "LogWarden", **self._headers()}
        try:
            async with asyncio.timeout(10):
                async with self._client.stream(
                    "GET", self._root + path, params=params, headers=headers, follow_redirects=False, auth=None,
                ) as response:
                    if response.status_code != 200:
                        raise GitProviderError(await self._error_code(response))
                    payload = json.loads(await _body(response))
                    return payload, page is not None and self._has_more(response, page)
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
            account = GitAccount(external_id=data["id"], login=data[self.login_field])
        except (KeyError, ValidationError):
            raise GitProviderError(GitProviderErrorCode.INVALID_RESPONSE) from None
        self._check_fields(account.login)
        return account

    def _repository(self, data: object) -> GitRepositoryMetadata:
        if not isinstance(data, dict):
            raise GitProviderError(GitProviderErrorCode.INVALID_RESPONSE)
        try:
            repo = GitRepositoryMetadata(
                external_id=data["id"], full_path=data[self.path_field],
                default_branch=data.get("default_branch"), visibility=data["visibility"],
            )
        except (KeyError, ValidationError):
            raise GitProviderError(GitProviderErrorCode.INVALID_RESPONSE) from None
        self._check_fields(repo.full_path, repo.default_branch or "")
        return repo

    async def get_repository(self, external_id: GitExternalId) -> GitRepositoryMetadata:
        key = EXTERNAL_ID.validate_python(external_id)
        data, _ = await self._get(f"{self.repository_endpoint}/{key}")
        repo = self._repository(data)
        if repo.external_id != key:
            raise GitProviderError(GitProviderErrorCode.INVALID_RESPONSE)
        return repo

    async def _repository_page(
        self, path: str, page: int, per_page: int, params: dict[str, str | int],
    ) -> GitRepositoryPage:
        data, more = await self._get(path, params={**params, "page": page, "per_page": per_page}, page=page)
        if not isinstance(data, list) or len(data) > per_page or (more and not data):
            raise GitProviderError(GitProviderErrorCode.INVALID_RESPONSE)
        try:
            return GitRepositoryPage(items=tuple(self._repository(row) for row in data), has_more=more)
        except ValidationError:
            raise GitProviderError(GitProviderErrorCode.INVALID_RESPONSE) from None
