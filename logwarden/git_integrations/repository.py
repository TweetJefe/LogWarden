from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from logwarden.git_integrations.models import GitConnection


class GitConnectionRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get(self, connection_id: UUID, *, lock: bool = False) -> GitConnection | None:
        return await self.session.get(GitConnection, connection_id, with_for_update=lock, populate_existing=True)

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
