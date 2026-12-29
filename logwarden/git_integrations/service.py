from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from time import monotonic_ns
from uuid import UUID

from sqlalchemy.exc import IntegrityError

from logwarden.auth.audit import audit
from logwarden.core.config import Settings
from logwarden.git_integrations.contracts import (
    GitConnectionCheck, GitOperationStatus, GitProvider, GitRepositoryDiscovery, GitRepositoryImportResult,
    GitRepositoryLookup, GitRepositoryQuery, ImportedRepositoryPage,
)
from logwarden.git_integrations.credentials import GitCredentialService
from logwarden.git_integrations.exceptions import (
    GitConnectionConflictError, GitConnectionNotFoundError, GitCredentialError, GitProviderError,
)
from logwarden.git_integrations.models import GitConnection
from logwarden.git_integrations.providers import open_git_provider
from logwarden.git_integrations.repository import GitConnectionRepository
from logwarden.git_integrations.schemas import (
    GitConnectionCreate, GitConnectionFilters, GitConnectionResponse, GitConnectionUpdate, GitExternalId,
    GitRepositoryCreate, GitRepositoryResponse, GitTokenUpdate,
)
from logwarden.users.schemas import UserResponse


class GitConnectionService:
    def __init__(self, repository: GitConnectionRepository, settings: Settings, actor: UserResponse):
        self.repository = repository
        self.settings = settings
        self.actor = actor

    @asynccontextmanager
    async def _write(self):
        try:
            async with self.repository.session.begin():
                yield
        except IntegrityError as exc:
            constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
            if constraint == "uq_git_connections_name":
                raise GitConnectionConflictError("Git connection name already exists") from None
            if constraint == "fk_git_repositories_connection":
                raise GitConnectionConflictError("Git connection is used by a repository") from None
            raise

    async def _get(self, connection_id: UUID, *, lock: bool = False) -> GitConnection:
        connection = await self.repository.get(connection_id, lock=lock)
        if connection is None:
            raise GitConnectionNotFoundError()
        return connection

    async def create(self, data: GitConnectionCreate) -> GitConnectionResponse:
        async with self._write():
            result = GitConnectionResponse.model_validate(await self.repository.create(data))
        audit("git.connection.created", user_id=self.actor.id, git_connection_id=result.id)
        return result

    async def list_connections(self, filters: GitConnectionFilters) -> list[GitConnectionResponse]:
        async with self.repository.session.begin():
            rows = await self.repository.list_connections(filters)
            return [GitConnectionResponse.model_validate(row) for row in rows]

    async def get(self, connection_id: UUID) -> GitConnectionResponse:
        async with self.repository.session.begin():
            return GitConnectionResponse.model_validate(await self._get(connection_id))

    async def update(self, connection_id: UUID, data: GitConnectionUpdate) -> GitConnectionResponse:
        async with self._write():
            connection = await self._get(connection_id, lock=True)
            await self.repository.update(connection, data)
            result = GitConnectionResponse.model_validate(connection)
        audit("git.connection.updated", user_id=self.actor.id, git_connection_id=connection_id)
        return result

    async def delete(self, connection_id: UUID) -> None:
        async with self._write():
            await self.repository.delete(await self._get(connection_id, lock=True))
        audit("git.connection.deleted", user_id=self.actor.id, git_connection_id=connection_id)

    async def update_token(self, connection_id: UUID, data: GitTokenUpdate) -> GitConnectionResponse:
        credentials = GitCredentialService(self.repository, self.settings.provider_encryption_key)
        return await credentials.update_token(connection_id, data, actor=self.actor)

    async def _call_provider[T](
        self, connection_id: UUID, operation: Callable[[GitProvider], Awaitable[T]],
    ) -> tuple[GitOperationStatus, T | None, int | None]:
        started = None
        try:
            async with open_git_provider(self.repository, connection_id, self.settings) as provider:
                started = monotonic_ns()
                result = await operation(provider)
                return "ok", result, (monotonic_ns() - started) // 1_000_000
        except GitProviderError as exc:
            latency = (monotonic_ns() - started) // 1_000_000 if started is not None else None
            return exc.code, None, latency
        except GitCredentialError:
            connection = await self.get(connection_id)
            if not connection.is_enabled:
                return "disabled", None, None
            if not connection.has_token:
                return "missing_token", None, None
            raise

    async def test_connection(self, connection_id: UUID) -> GitConnectionCheck:
        status, account, latency = await self._call_provider(connection_id, lambda provider: provider.check_connection())
        return GitConnectionCheck(status=status, account=account, latency_ms=latency)

    async def list_repositories(self, connection_id: UUID, query: GitRepositoryQuery) -> GitRepositoryDiscovery:
        status, page, latency = await self._call_provider(
            connection_id, lambda provider: provider.list_repositories(query),
        )
        event = "git.repositories.listed" if status == "ok" else "git.repositories.list_failed"
        audit(event, user_id=self.actor.id, git_connection_id=connection_id)
        return GitRepositoryDiscovery(
            status=status, latency_ms=latency, page=query.page, per_page=query.per_page,
            items=page.items if page else (), has_more=page.has_more if page else False,
        )

    async def get_repository(self, connection_id: UUID, external_id: GitExternalId) -> GitRepositoryLookup:
        status, repository, latency = await self._call_provider(
            connection_id, lambda provider: provider.get_repository(external_id),
        )
        event = "git.repository.lookup" if status == "ok" else "git.repository.lookup_failed"
        audit(event, user_id=self.actor.id, git_connection_id=connection_id)
        return GitRepositoryLookup(status=status, latency_ms=latency, repository=repository)

    async def import_repository(self, connection_id: UUID, external_id: GitExternalId) -> GitRepositoryImportResult:
        async with self.repository.session.begin():
            connection = GitConnectionResponse.model_validate(await self._get(connection_id))
            previous = await self.repository.find_imported(connection_id, external_id)
            revision = previous.updated_at if previous is not None else None

        status, metadata, latency = await self._call_provider(
            connection_id, lambda provider: provider.get_repository(external_id),
        )
        if metadata is None:
            audit("git.repository.import_failed", user_id=self.actor.id, git_connection_id=connection_id)
            return GitRepositoryImportResult(status=status, latency_ms=latency)

        async with self._write():
            current = await self._get(connection_id, lock=True)
            if GitConnectionResponse.model_validate(current) != connection:
                raise GitConnectionConflictError("Git connection changed during import. Try again.")
            data = GitRepositoryCreate(connection_id=connection_id, **metadata.model_dump())
            existing = await self.repository.find_imported(connection_id, external_id)
            current_revision = existing.updated_at if existing is not None else None
            if current_revision != revision and (existing is None or GitRepositoryCreate.model_validate(existing) != data):
                raise GitConnectionConflictError("Repository changed during import. Try again.")
            saved = GitRepositoryResponse.model_validate(await self.repository.save_repository(existing, data))
        audit("git.repository.imported", user_id=self.actor.id, git_connection_id=connection_id)
        return GitRepositoryImportResult(status="ok", latency_ms=latency, repository=saved)

    async def list_imported(self, connection_id: UUID, query: GitRepositoryQuery) -> ImportedRepositoryPage:
        async with self.repository.session.begin():
            await self._get(connection_id)
            rows = await self.repository.list_imported(connection_id, query)
            return ImportedRepositoryPage(
                page=query.page, per_page=query.per_page, has_more=len(rows) > query.per_page,
                items=tuple(GitRepositoryResponse.model_validate(row) for row in rows[:query.per_page]),
            )
