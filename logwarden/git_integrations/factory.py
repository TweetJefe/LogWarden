from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from inspect import iscoroutinefunction
from uuid import UUID

import httpx
from pydantic import SecretStr

from logwarden.git_integrations.contracts import GitProvider
from logwarden.git_integrations.credentials import resolve_git_credentials
from logwarden.git_integrations.enums import GitProviderErrorCode, GitProviderType
from logwarden.git_integrations.exceptions import GitProviderError
from logwarden.git_integrations.repository import GitConnectionRepository


class GitProviderFactory:
    def __init__(self, providers: Iterable[type[GitProvider]]):
        self._providers: dict[GitProviderType, type[GitProvider]] = {}
        for provider in providers:
            kind = getattr(provider, "provider_type", None)
            if not isinstance(kind, GitProviderType):
                raise ValueError("Invalid Git provider type")
            if not isinstance(provider, type) or not all(
                iscoroutinefunction(getattr(provider, method, None))
                and getattr(provider, method) is not getattr(GitProvider, method)
                for method in ("check_connection", "list_repositories", "get_repository")
            ):
                raise TypeError("Expected an asynchronous Git provider class")
            if kind in self._providers:
                raise ValueError(f"Duplicate Git provider: {kind.value}")
            self._providers[kind] = provider

    @asynccontextmanager
    async def connect(
        self, repository: GitConnectionRepository, connection_id: UUID, master_key: SecretStr | None,
    ) -> AsyncIterator[GitProvider]:
        credentials = await resolve_git_credentials(repository, connection_id, master_key)
        provider = self._providers.get(credentials.connection.provider_type)
        if provider is None:
            raise GitProviderError(GitProviderErrorCode.UNSUPPORTED_PROVIDER)
        async with httpx.AsyncClient(timeout=10.0, trust_env=False, follow_redirects=False) as client:
            yield provider(credentials, client=client)
