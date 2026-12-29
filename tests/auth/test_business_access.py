from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from logwarden.auth.models import AuthSession
from logwarden.auth.permissions import Permission, ROLE_PERMISSIONS
from logwarden.db.dependencies import get_session
from logwarden.detection.models import Detection, DetectionRule
from logwarden.evidence.models import Evidence
from logwarden.git_integrations.models import GitConnection, GitRepository
from logwarden.incidents.models import Incident, IncidentStatusChange
from logwarden.investigations.models import Investigation
from logwarden.main import app
from logwarden.model_profiles.models import ModelProfile
from logwarden.monitoring.models import LogCursor
from logwarden.notifications.models import Notification, NotificationRead
from logwarden.providers.models import ProviderConfiguration
from logwarden.services.models import Service, ServiceDeployment
from logwarden.users.enums import UserRole
from logwarden.users.models import User

pytestmark = pytest.mark.anyio
INCIDENT_ID, RUN_ID, DELETE_INCIDENT_ID, DELETE_RUN_ID = [uuid4() for _ in range(4)]
INCIDENT = {"service_name": "payments", "description": "Timeout", "error_code": 500}
MODEL = {"model_provider": "local", "model_name": "log-errors"}
MANAGED_USER_ID, MANAGED_SESSION_ID = uuid4(), uuid4()
NEW_USER = {"username": "new_member", "password": "ExamplePassword123!"}
SERVICE_ID = uuid4()
SERVICE = {"name": "billing", "environment": "staging", "log_path": "billing/app.jsonl"}
RULE_ID = uuid4()
RULES = "/services/{service_id}/detection-rules"
RULE = {"name": "Timeouts", "status_code": 504, "threshold": 3, "window_seconds": 60}
GIT_CONNECTION_ID = uuid4()
GIT_CONNECTION = {"name": "GitLab", "provider_type": "gitlab"}
GIT_PATH = "/git-connections/{connection_id}"
PROVIDER_ID = uuid4()
PROVIDER = {"name": "Local model", "provider_type": "ollama", "base_url": "http://local:11434"}
PROVIDER_PATH = "/providers/{provider_id}"
PROFILE_ID, PROFILE_PROVIDER_ID = uuid4(), uuid4()
PROFILE = {"name": "First", "model_name": "team/llm", "provider_id": str(PROFILE_PROVIDER_ID)}
PROFILE_PATH = "/model-profiles/{profile_id}"
ROUTES = [
    ("GET", "/git-connections", Permission.GIT_CONNECTION_MANAGE, None, 200),
    ("GET", GIT_PATH, Permission.GIT_CONNECTION_MANAGE, None, 200),
    ("POST", "/git-connections", Permission.GIT_CONNECTION_MANAGE, GIT_CONNECTION, 201),
    ("PATCH", GIT_PATH, Permission.GIT_CONNECTION_MANAGE, {"is_enabled": False}, 200),
    ("PUT", GIT_PATH + "/token", Permission.GIT_CONNECTION_MANAGE, {"token": None}, 200),
    ("POST", GIT_PATH + "/test", Permission.GIT_CONNECTION_MANAGE, None, 200),
    ("GET", GIT_PATH + "/repositories", Permission.GIT_CONNECTION_MANAGE, None, 200),
    ("GET", GIT_PATH + "/repositories/{external_id}", Permission.GIT_CONNECTION_MANAGE, None, 200),
    ("POST", GIT_PATH + "/imported-repositories", Permission.GIT_CONNECTION_MANAGE, {"external_id": 42}, 200),
    ("GET", GIT_PATH + "/imported-repositories", Permission.GIT_CONNECTION_MANAGE, None, 200),
    ("DELETE", GIT_PATH, Permission.GIT_CONNECTION_MANAGE, None, 204),
    ("GET", "/model-profiles", Permission.MODEL_PROFILE_READ, None, 200),
    ("GET", PROFILE_PATH, Permission.MODEL_PROFILE_READ, None, 200),
    ("POST", "/model-profiles", Permission.MODEL_PROFILE_MANAGE, PROFILE, 201),
    ("PATCH", PROFILE_PATH, Permission.MODEL_PROFILE_MANAGE, {"is_enabled": False}, 200),
    ("DELETE", PROFILE_PATH, Permission.MODEL_PROFILE_MANAGE, None, 204),
    ("GET", "/providers", Permission.PROVIDER_MANAGE, None, 200),
    ("GET", PROVIDER_PATH, Permission.PROVIDER_MANAGE, None, 200),
    ("POST", "/providers", Permission.PROVIDER_MANAGE, PROVIDER, 201),
    ("PATCH", PROVIDER_PATH, Permission.PROVIDER_MANAGE, {"is_enabled": False}, 200),
    ("POST", PROVIDER_PATH + "/test", Permission.PROVIDER_MANAGE, None, 200),
    ("GET", PROVIDER_PATH + "/models", Permission.PROVIDER_MANAGE, None, 200),
    ("DELETE", PROVIDER_PATH, Permission.PROVIDER_MANAGE, None, 204),
    ("GET", "/notifications", Permission.NOTIFICATION_READ, None, 200),
    ("GET", "/notifications/unread-count", Permission.NOTIFICATION_READ, None, 200),
    ("PUT", "/notifications/read", Permission.NOTIFICATION_READ, {"ids": [str(uuid4())]}, 204),
    ("GET", RULES, Permission.SERVICE_READ, None, 200),
    ("GET", RULES + "/{rule_id}", Permission.SERVICE_READ, None, 200),
    ("GET", "/services/{service_id}/detections", Permission.SERVICE_READ, None, 200),
    ("GET", "/services/{service_id}/detection-groups", Permission.SERVICE_READ, None, 200),
    ("POST", RULES, Permission.SERVICE_MANAGE, RULE, 201),
    ("PATCH", RULES + "/{rule_id}", Permission.SERVICE_MANAGE, {"is_enabled": False}, 200),
    ("DELETE", RULES + "/{rule_id}", Permission.SERVICE_MANAGE, None, 204),
    ("GET", "/services", Permission.SERVICE_READ, None, 200),
    ("GET", "/services/{service_id}", Permission.SERVICE_READ, None, 200),
    ("GET", "/services/{service_id}/deployments", Permission.SERVICE_READ, None, 200),
    ("POST", "/services/{service_id}/deployments", Permission.SERVICE_MANAGE,
     {"commit_sha": "a" * 40, "deployed_at": "2026-01-02T03:04:05Z"}, 201),
    ("GET", "/services/{service_id}/monitoring", Permission.SERVICE_READ, None, 200),
    ("POST", "/services", Permission.SERVICE_MANAGE, SERVICE, 201),
    ("PATCH", "/services/{service_id}", Permission.SERVICE_MANAGE, {"is_monitoring_enabled": True}, 200),
    ("DELETE", "/services/{service_id}", Permission.SERVICE_MANAGE, None, 204),
    ("GET", "/audit-logs", Permission.AUDIT_READ, None, 200),
    ("GET", "/users", Permission.USER_READ, None, 200),
    ("GET", "/users/{user_id}", Permission.USER_READ, None, 200),
    ("POST", "/users", Permission.USER_CREATE, NEW_USER, 201),
    ("PATCH", "/users/{user_id}", Permission.USER_UPDATE, {"username": "renamed"}, 200),
    ("PATCH", "/users/{user_id}/role", Permission.USER_CHANGE_ROLE, {"role": "admin"}, 200),
    ("PATCH", "/users/{user_id}/status", Permission.USER_CHANGE_STATUS, {"is_active": True}, 200),
    ("GET", "/users/{user_id}/sessions", Permission.USER_SESSION_READ, None, 200),
    ("DELETE", "/users/{user_id}/sessions/{session_id}", Permission.USER_SESSION_REVOKE, None, 204),
    ("DELETE", "/users/{user_id}/sessions", Permission.USER_SESSION_REVOKE, None, 204),
    (
        "PATCH", "/users/{user_id}/password", Permission.USER_RESET_PASSWORD,
        {"new_password": "NewMemberPassword123!"}, 204,
    ),
    ("GET", "/incidents", Permission.INCIDENT_READ, None, 200),
    ("GET", "/incidents/{incident_id}", Permission.INCIDENT_READ, None, 200),
    ("GET", "/incidents/{incident_id}/status-history", Permission.INCIDENT_READ, None, 200),
    ("PATCH", "/incidents/{incident_id}/status", Permission.INCIDENT_UPDATE, {"status": "acknowledged"}, 200),
    ("POST", "/incidents", Permission.INCIDENT_CREATE, INCIDENT, 201),
    ("PATCH", "/incidents/{incident_id}", Permission.INCIDENT_UPDATE, {"description": "Changed"}, 200),
    ("GET", "/investigations", Permission.INVESTIGATION_LIST, None, 200),
    ("GET", "/investigations/usage", Permission.AI_USAGE_READ, None, 200),
    ("GET", "/investigations/{investigation_id}", Permission.INVESTIGATION_READ, None, 200),
    ("GET", "/investigations/{investigation_id}/report", Permission.INVESTIGATION_READ, None, 404),
    ("POST", "/investigations", Permission.INVESTIGATION_CREATE, {**MODEL, "incident_id": str(INCIDENT_ID)}, 201),
    ("PATCH", "/investigations/{investigation_id}", Permission.INVESTIGATION_UPDATE, MODEL, 200),
    ("PUT", "/investigations/{investigation_id}/evidence", Permission.EVIDENCE_CAPTURE, None, 200),
    ("GET", "/investigations/{investigation_id}/evidence", Permission.EVIDENCE_READ, None, 200),
    ("POST", "/investigations/{investigation_id}/start", Permission.INVESTIGATION_START, None, 202),
    ("DELETE", "/investigations/{investigation_id}", Permission.INVESTIGATION_DELETE, None, 204),
    ("DELETE", "/incidents/{incident_id}", Permission.INCIDENT_DELETE, None, 204),
]


def route_url(method, path, user_id=None):
    return "/api/v1" + path.format(
        user_id=user_id or uuid4(),
        session_id=MANAGED_SESSION_ID,
        service_id=SERVICE_ID,
        rule_id=RULE_ID,
        connection_id=GIT_CONNECTION_ID,
        external_id=42,
        provider_id=PROVIDER_ID,
        profile_id=PROFILE_ID,
        incident_id=DELETE_INCIDENT_ID if method == "DELETE" else INCIDENT_ID,
        investigation_id=DELETE_RUN_ID if method == "DELETE" else RUN_ID,
    )


@pytest.fixture
async def business_data(user, session: AsyncSession, monkeypatch):
    async with session.begin():
        connection = await session.connection()
        for model in (GitConnection, GitRepository, ProviderConfiguration, ModelProfile, Service, ServiceDeployment,
                      LogCursor, DetectionRule, Detection,
                      Incident, IncidentStatusChange,
                      Investigation, Evidence, Notification, NotificationRead):
            await connection.run_sync(model.__table__.create)
        session.add(GitConnection(
            id=GIT_CONNECTION_ID, name="GitHub", provider_type="github", base_url="https://github.com",
        ))
        session.add(ProviderConfiguration(id=PROFILE_PROVIDER_ID, name="Profile provider", provider_type="openrouter"))
        await session.flush()
        session.add(ModelProfile(id=PROFILE_ID, name="Seed", provider_id=PROFILE_PROVIDER_ID, model_name="seed"))
        session.add(ProviderConfiguration(id=PROVIDER_ID, name="Cloud", provider_type="openrouter"))
        session.add(Service(id=SERVICE_ID, name="billing", environment="development", log_path="dev.jsonl", git_repository="billing"))
        session.add(User(id=MANAGED_USER_ID, username="member", password_hash="unused"))
        session.add_all([Incident(id=value, **INCIDENT) for value in (INCIDENT_ID, DELETE_INCIDENT_ID)])
        await session.flush()
        session.add(DetectionRule(id=RULE_ID, service_id=SERVICE_ID, **{**RULE, "name": "Seed"}))
        session.add_all([
            Investigation(id=value, incident_id=INCIDENT_ID, **MODEL) for value in (RUN_ID, DELETE_RUN_ID)
        ])
        await session.flush()
        now = datetime.now(UTC)
        session.add(AuthSession(
            id=MANAGED_SESSION_ID, user_id=MANAGED_USER_ID, refresh_jti=uuid4(),
            expires_at=now + timedelta(hours=1),
        ))
        session.add(Evidence(
            investigation_id=RUN_ID, service_name="payments", source_path="app.jsonl",
            window_start=now - timedelta(minutes=5), window_end=now, matched_count=0, lines=[],
        ))

    async def request_session():
        async with AsyncSession(
            bind=session.bind, join_transaction_mode="create_savepoint", expire_on_commit=False,
        ) as scoped:
            yield scoped

    monkeypatch.setitem(app.dependency_overrides, get_session, request_session)


async def test_openapi_covers_every_business_operation(client: AsyncClient):
    paths = (await client.get("/openapi.json")).json()["paths"]
    routes = {
        (method.upper(), path): operation
        for path, methods in paths.items()
        if path.startswith("/api/v1/") and not path.startswith("/api/v1/auth/")
        for method, operation in methods.items()
    }
    assert set(routes) == {(method, "/api/v1" + path) for method, path, *_ in ROUTES}
    for operation in routes.values():
        assert operation["security"] == [{"BearerAuth": []}]
        assert {"401", "403"} <= operation["responses"].keys()


@pytest.mark.parametrize("value", [None, "Bearer invalid.token"])
async def test_anonymous_access_rejected(client: AsyncClient, value):
    headers = {"Authorization": value} if value else {}
    for method, path, _, body, _ in ROUTES:
        response = await client.request(method, route_url(method, path), json=body, headers=headers)
        assert response.status_code == 401, (method, path)
        assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize("role", list(UserRole))
async def test_business_permissions(
    client: AsyncClient, pair, user, business_data, session: AsyncSession, role, credentials,
):
    headers = {"Authorization": f"Bearer {pair['access_token']}"}
    async with session.begin():
        await session.execute(update(User).where(User.id == user.id).values(role=role))

    for method, path, permission, body, success in ROUTES:
        target_id = MANAGED_USER_ID if permission in {
            Permission.USER_RESET_PASSWORD, Permission.USER_SESSION_READ, Permission.USER_SESSION_REVOKE,
        } else user.id
        if permission == Permission.USER_RESET_PASSWORD:
            body = {**body, "current_password": credentials["password"]}
        response = await client.request(method, route_url(method, path, target_id), json=body, headers=headers)
        expected = success if permission in ROLE_PERMISSIONS[role] else 403
        assert response.status_code == expected, (role, method, path, response.status_code)
        if expected == 403:
            assert response.json() == {"detail": "Insufficient permissions"}
            assert response.headers["cache-control"] == "no-store"
            assert "www-authenticate" not in response.headers


async def test_usage_empty_period_and_cache_policy(client, pair, user, business_data, session):
    headers = {"Authorization": f"Bearer {pair['access_token']}"}
    async with session.begin():
        await session.execute(update(User).where(User.id == user.id).values(role=UserRole.ADMIN))
    path = "/api/v1/investigations/usage"
    response = await client.get(path, headers=headers)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    summary = response.json()
    assert summary["period"] == "month"
    assert summary["totals"]["investigations"] == 0
    assert summary["by_model"] == summary["by_agent"] == []
    assert (await client.get(path, params={"period": "invalid"}, headers=headers)).status_code == 422


async def test_business_access_changes_with_role_and_logout(
    client: AsyncClient, pair, user, business_data, session: AsyncSession,
):
    headers = {"Authorization": f"Bearer {pair['access_token']}"}
    url = route_url("GET", "/investigations/{investigation_id}/evidence")
    for role, expected in [(UserRole.ENGINEER, 200), (UserRole.VIEWER, 403), (UserRole.ADMIN, 200)]:
        async with session.begin():
            await session.execute(update(User).where(User.id == user.id).values(role=role))
        assert (await client.get(url, headers=headers)).status_code == expected

    assert (await client.post("/api/v1/auth/logout", headers=headers)).status_code == 204
    assert (await client.get(url, headers=headers)).status_code == 401
