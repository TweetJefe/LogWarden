from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from requests_toolbelt.adapters.appengine import monkeypatch
from sqlalchemy.exc import SQLAlchemyError

from logwarden.db.dependencies import get_session
from logwarden.main import app


@pytest.fixture
def client():
    with TestClient(app) as client:
        yield client

@pytest.fixture
def mock_session(mockeypatch):
    session = AsyncMock()
    monkeypatch.setitem(
        app.dependency_overrides,
        get_session,
        lambda: session,
    )

    return session

def test_health_check(client):
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}

def test_readiness_check(client, mock_session):
    response = client.get("/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ready"}

    mock_session.execute.assert_awaited_once()

def test_readiness_check_db_unavailable(client, mock_session):
    mock_session.execute.side_effect = SQLAlchemyError()

    response = client.get("/ready")

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}

    mock_session.execute.assert_awaited_once()