import base64
import os
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import SecretStr

from logwarden.git_integrations.enums import GitProviderType
from logwarden.git_integrations.models import GitConnection, GitRepository
from logwarden.git_integrations.repository import GitConnectionRepository
from logwarden.git_integrations.schemas import GitConnectionCreate
from logwarden.users.enums import UserRole
from logwarden.users.schemas import UserResponse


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


@pytest.fixture
def key():
    return SecretStr(base64.urlsafe_b64encode(os.urandom(32)).decode("ascii"))


@pytest.fixture
def admin():
    now = datetime.now(UTC)
    return UserResponse(
        id=uuid4(), username="admin", role=UserRole.ADMIN, is_active=True,
        created_at=now, updated_at=now, last_login_at=None,
    )


@pytest.fixture
def repository(session, connections):
    return GitConnectionRepository(session)
