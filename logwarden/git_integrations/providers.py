from contextlib import AbstractAsyncContextManager
from uuid import UUID

from logwarden.core.config import Settings
from logwarden.git_integrations.contracts import GitProvider
from logwarden.git_integrations.factory import GitProviderFactory
from logwarden.git_integrations.github import GitHubProvider
from logwarden.git_integrations.gitlab import GitLabProvider
from logwarden.git_integrations.repository import GitConnectionRepository

_factory = GitProviderFactory([GitHubProvider, GitLabProvider])


def open_git_provider(
    repository: GitConnectionRepository, connection_id: UUID, settings: Settings,
) -> AbstractAsyncContextManager[GitProvider]:
    return _factory.connect(repository, connection_id, settings.provider_encryption_key)
