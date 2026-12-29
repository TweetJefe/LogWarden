from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from logwarden.git_integrations.contracts import GitRepositoryQuery
from logwarden.git_integrations.models import GitConnection, GitRepository
from logwarden.git_integrations.schemas import (
    GitConnectionCreate, GitConnectionFilters, GitConnectionUpdate, GitRepositoryCreate,
)


class GitConnectionRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get(self, connection_id: UUID, *, lock: bool = False) -> GitConnection | None:
        return await self.session.get(GitConnection, connection_id, with_for_update=lock, populate_existing=True)

    async def list_connections(self, filters: GitConnectionFilters) -> list[GitConnection]:
        statement = select(GitConnection).order_by(GitConnection.name, GitConnection.id)
        if filters.provider_type is not None:
            statement = statement.where(GitConnection.provider_type == filters.provider_type)
        if filters.is_enabled is not None:
            statement = statement.where(GitConnection.is_enabled == filters.is_enabled)
        return list(await self.session.scalars(statement.limit(filters.limit).offset(filters.offset)))

    async def create(self, data: GitConnectionCreate) -> GitConnection:
        connection = GitConnection(**data.model_dump())
        self.session.add(connection)
        await self.session.flush()
        await self.session.refresh(connection)
        return connection

    async def update(self, connection: GitConnection, data: GitConnectionUpdate) -> None:
        for name, value in data.model_dump(exclude_unset=True).items():
            setattr(connection, name, value)
        await self.session.flush()
        await self.session.refresh(connection)

    async def delete(self, connection: GitConnection) -> None:
        await self.session.delete(connection)
        await self.session.flush()

    async def store_encrypted_token(self, connection: GitConnection, encrypted: bytes | None) -> None:
        connection.encrypted_token = encrypted
        await self.session.flush()
        await self.session.refresh(connection)

    async def credentials(self, connection_id: UUID) -> tuple[GitConnection, bytes] | None:
        statement = select(GitConnection, GitConnection.encrypted_token).where(
            GitConnection.id == connection_id, GitConnection.is_enabled, GitConnection.encrypted_token.is_not(None),
        ).execution_options(populate_existing=True)
        row = (await self.session.execute(statement)).one_or_none()
        return (row[0], row[1]) if row else None

    async def find_imported(self, connection_id: UUID, external_id: int) -> GitRepository | None:
        statement = select(GitRepository).where(
            GitRepository.connection_id == connection_id, GitRepository.external_id == external_id,
        ).execution_options(populate_existing=True)
        return await self.session.scalar(statement)

    async def save_repository(self, repository: GitRepository | None, data: GitRepositoryCreate) -> GitRepository:
        if repository is None:
            repository = GitRepository(**data.model_dump())
            self.session.add(repository)
        else:
            repository.full_path = data.full_path
            repository.default_branch = data.default_branch
            repository.visibility = data.visibility
        await self.session.flush()
        await self.session.refresh(repository)
        return repository

    async def list_imported(self, connection_id: UUID, query: GitRepositoryQuery) -> list[GitRepository]:
        statement = select(GitRepository).where(GitRepository.connection_id == connection_id)
        if query.search is not None:
            statement = statement.where(GitRepository.full_path.icontains(query.search, autoescape=True))
        statement = statement.order_by(GitRepository.full_path, GitRepository.external_id)
        statement = statement.limit(query.per_page + 1).offset((query.page - 1) * query.per_page)
        return list(await self.session.scalars(statement))
