import pytest

from logwarden.git_integrations.enums import GitProviderType
from logwarden.git_integrations.models import GitConnection, GitRepository
from logwarden.git_integrations.schemas import GitConnectionCreate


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
