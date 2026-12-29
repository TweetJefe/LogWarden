from uuid import uuid4

import pytest
from sqlalchemy import delete, insert
from sqlalchemy.exc import IntegrityError

from logwarden.git_integrations.enums import GitProviderType, RepositoryVisibility
from logwarden.git_integrations.models import GitConnection, GitRepository
from logwarden.git_integrations.schemas import (
    GitConnectionCreate, GitConnectionResponse, GitRepositoryCreate, GitRepositoryResponse,
)

pytestmark = pytest.mark.anyio


@pytest.fixture
async def connections(session):
    async with session.begin():
        db = await session.connection()
        await db.run_sync(GitConnection.__table__.create)
        await db.run_sync(GitRepository.__table__.create)
        github = GitConnection(name="Team", provider_type=GitProviderType.GITHUB, base_url="https://github.com")
        settings = GitConnectionCreate(
            name="Company", provider_type=GitProviderType.GITLAB, base_url="https://git.example.org/gitlab/",
        )
        gitlab = GitConnection(**settings.model_dump())
        session.add_all([github, gitlab])
        await session.flush()
        return github.id, gitlab.id


async def test_repository_identity_survives_rename_and_is_scoped_to_connection(session, connections):
    github_id, gitlab_id = connections
    async with session.begin():
        github = GitConnectionResponse.model_validate(await session.get(GitConnection, github_id))
        assert github.id.version == 7 and github.is_enabled and github.provider_type is GitProviderType.GITHUB
        data = GitRepositoryCreate(
            connection_id=gitlab_id, external_id=2**32, full_path="team/backend/payments",
            visibility=RepositoryVisibility.INTERNAL, default_branch="release/stable",
        )
        gitlab = GitConnectionResponse.model_validate(await session.get(GitConnection, gitlab_id))
        assert gitlab.base_url == "https://git.example.org/gitlab"
        assert set(gitlab.model_dump()) == {
            "id", "name", "provider_type", "base_url", "is_enabled", "created_at", "updated_at",
        }
        repo = GitRepository(**data.model_dump())
        other = GitRepository(
            connection_id=github_id, external_id=data.external_id, full_path="team/payments",
            visibility=RepositoryVisibility.PRIVATE,
        )
        session.add_all([repo, other])
        await session.flush()
        assert repo.id.version == 7 and repo.id != other.id
        assert GitRepositoryResponse.model_validate(other).default_branch is None
        repo.full_path = "team/backend/billing"
        key = repo.id

    session.expunge_all()
    async with session.begin():
        saved = GitRepositoryResponse.model_validate(await session.get(GitRepository, key))
        assert saved.id == key and saved.external_id == data.external_id and saved.connection_id == gitlab_id
        assert saved.full_path == "team/backend/billing" and saved.default_branch == "release/stable"
        assert saved.visibility is RepositoryVisibility.INTERNAL
        assert (await session.get(GitRepository, other.id)).full_path == "team/payments"


async def test_repository_cannot_be_duplicated_or_orphaned(session, connections):
    key, _ = connections
    statement = insert(GitRepository).values(
        connection_id=key, external_id=10, full_path="team/service", visibility="private",
    )
    async with session.begin():
        await session.execute(statement)
        await session.execute(statement.values(external_id=11, full_path="team/worker"))
    for invalid in (
        statement.values(full_path="team/new-name"),
        statement.values(connection_id=uuid4()),
        delete(GitConnection).where(GitConnection.id == key),
    ):
        with pytest.raises(IntegrityError):
            async with session.begin():
                await session.execute(invalid)


@pytest.mark.parametrize("changes", [
    {"name": "tEaM"}, {"name": " "}, {"provider_type": "other"}, {"base_url": "https://other.invalid"},
    {"provider_type": "gitlab", "base_url": "https://user:token@git.example.org"},
])
async def test_database_enforces_connection_invariants(session, connections, changes):
    values = {"name": "New", "provider_type": "github", "base_url": "https://github.com"}
    with pytest.raises(IntegrityError):
        async with session.begin():
            await session.execute(insert(GitConnection).values(values | changes))


@pytest.mark.parametrize("changes", [
    {"external_id": -1}, {"full_path": "team/../service"}, {"default_branch": ""}, {"visibility": "unknown"},
])
async def test_database_enforces_repository_invariants(session, connections, changes):
    key, _ = connections
    values = {"connection_id": key, "external_id": 10, "full_path": "team/service", "visibility": "public"}
    with pytest.raises(IntegrityError):
        async with session.begin():
            await session.execute(insert(GitRepository).values(values | changes))
