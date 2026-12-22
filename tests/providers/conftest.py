import pytest

from logwarden.providers.models import ProviderConfiguration
from logwarden.providers.repository import ProviderRepository


@pytest.fixture
async def repository(session):
    async with session.begin():
        connection = await session.connection()
        await connection.run_sync(ProviderConfiguration.__table__.create)
    return ProviderRepository(session)
