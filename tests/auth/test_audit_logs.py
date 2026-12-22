import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from logwarden.audit.models import AuditEvent
from logwarden.audit.repository import AuditRepository

pytestmark = pytest.mark.anyio
AUDIT = "/api/v1/audit-logs"
USERS = "/api/v1/users"
LOGIN = "/api/v1/auth/login"
MEMBER = {"username": "member", "password": "SessionTestPassword!"}


@pytest.fixture
async def member(client, admin_headers):
    response = await client.post(USERS, headers=admin_headers, json=MEMBER)
    assert response.status_code == 201
    return response.json()


async def test_user_change_history(client, admin_headers, user, member):
    url = f"{USERS}/{member['id']}"
    for path, body in (
        ("", {"username": "renamed"}),
        ("/role", {"role": "engineer"}),
        ("/status", {"is_active": False}),
        ("/status", {"is_active": True}),
    ):
        for _ in range(2):
            assert (await client.patch(url + path, headers=admin_headers, json=body)).status_code == 200

    response = await client.get(AUDIT, headers=admin_headers, params={"target_user_id": member["id"]})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    events = response.json()
    assert [event["action"] for event in events] == [
        "user.enabled", "user.disabled", "user.role_changed", "user.renamed", "user.created",
    ]
    assert all(event["actor_id"] == str(user.id) for event in events)
    assert all(event["target_user_id"] == member["id"] for event in events)
    assert events[0]["details"] == {"previous_is_active": False, "is_active": True, "revoked_sessions": 0}
    assert events[1]["details"] == {"previous_is_active": True, "is_active": False, "revoked_sessions": 0}
    assert events[2]["details"] == {"previous_role": "viewer", "role": "engineer"}
    assert events[3]["details"] == {"previous_username": "member", "username": "renamed"}
    assert events[4]["details"] == {"username": "member", "role": "viewer", "is_active": True}


async def test_admin_session_and_password_events_exclude_secrets(
    client, admin_headers, credentials, member, session, token_service,
):
    url = f"{USERS}/{member['id']}"
    pairs = [(await client.post(LOGIN, json=MEMBER)).json() for _ in range(3)]
    sid = token_service.decode_access_token(pairs[0]["access_token"]).session_id
    assert (await client.delete(f"{url}/sessions/{sid}", headers=admin_headers)).status_code == 204
    for _ in range(2):
        assert (await client.delete(f"{url}/sessions", headers=admin_headers)).status_code == 204
    assert (await client.post(LOGIN, json=MEMBER)).status_code == 200
    body = {"current_password": credentials["password"], "new_password": "ReplacementPassword!"}
    assert (await client.patch(f"{url}/password", headers=admin_headers, json=body)).status_code == 204

    async with session.begin():
        rows = list(await session.scalars(
            select(AuditEvent).where(AuditEvent.target_user_id == UUID(member["id"]))
            .order_by(AuditEvent.created_at, AuditEvent.id)
        ))
    assert [(row.action, row.details) for row in rows[1:]] == [
        ("user.session_revoked", {"revoked_sessions": 1}),
        ("user.sessions_revoked", {"revoked_sessions": 2}),
        ("user.password_reset", {"revoked_sessions": 1}),
    ]
    serialized = json.dumps([row.details for row in rows])
    for value in [*body.values(), MEMBER["password"], str(sid), "$argon2", "refresh_jti"]:
        assert value not in serialized
    for pair in pairs:
        assert pair["access_token"] not in serialized
        assert pair["refresh_token"] not in serialized


async def test_filters_time_bounds_and_pagination(client, admin_headers, user, member, session):
    start = datetime(2026, 1, 1, tzinfo=UTC)
    async with session.begin():
        for index in range(3):
            session.add(AuditEvent(
                id=UUID(int=index + 1), created_at=start + timedelta(hours=index // 2),
                actor_id=user.id, target_user_id=UUID(member["id"]),
                action="user.sessions_revoked", details={"revoked_sessions": 1},
            ))

    async def ids(**params):
        response = await client.get(AUDIT, headers=admin_headers, params=params)
        assert response.status_code == 200
        return [UUID(event["id"]).int for event in response.json()]

    filters = dict(actor_id=str(user.id), target_user_id=member["id"], action="user.sessions_revoked")
    assert await ids(**filters) == [3, 2, 1]
    assert await ids(**filters, limit=1, offset=1) == [2]
    assert await ids(**filters, offset=3) == []
    assert await ids(**filters, created_from=start.isoformat(),
                     created_to=(start + timedelta(hours=1)).isoformat()) == [2, 1]
    assert await ids(**filters, created_from=(start + timedelta(hours=1)).isoformat()) == [3]
    assert await ids(actor_id=member["id"]) == []
    assert await ids(target_user_id=str(uuid4())) == []
    assert await ids(action="user.role_changed") == []


async def test_invalid_audit_filters(client, admin_headers):
    timestamp = "2026-01-01T00:00:00Z"
    for params in (
        {"limit": 0}, {"limit": 101}, {"offset": -1}, {"actor_id": "bad"},
        {"target_user_id": "invalid"}, {"action": "unknown"}, {"unknown": "filter"},
        {"created_from": "2026-01-01T12:00:00"}, {"created_from": timestamp, "created_to": timestamp},
        {"created_from": timestamp, "created_to": "2025-01-01T00:00:00Z"},
    ):
        assert (await client.get(AUDIT, headers=admin_headers, params=params)).status_code == 422, params


async def test_failures_and_self_service_do_not_add_admin_events(
    client, admin_headers, user, member,
):
    before = (await client.get(AUDIT, headers=admin_headers)).json()
    assert (await client.post(USERS, headers=admin_headers, json=MEMBER)).status_code == 409
    rename = await client.patch(
        f"{USERS}/{member['id']}", headers=admin_headers, json={"username": user.username},
    )
    assert rename.status_code == 409
    denied = await client.patch(
        f"{USERS}/{user.id}/status", headers=admin_headers, json={"is_active": False},
    )
    assert denied.status_code == 409
    pair = (await client.post(LOGIN, json=MEMBER)).json()
    headers = {"Authorization": f"Bearer {pair['access_token']}"}
    assert (await client.get(AUDIT, headers=headers)).status_code == 403
    assert (await client.delete("/api/v1/auth/me/sessions", headers=headers)).status_code == 204
    assert (await client.get(AUDIT, headers=admin_headers)).json() == before


async def test_failed_audit_insert_rolls_back_status_and_revocation(
    client, admin_headers, member, monkeypatch,
):
    pair = (await client.post(LOGIN, json=MEMBER)).json()
    headers = {"Authorization": f"Bearer {pair['access_token']}"}
    before = (await client.get(AUDIT, headers=admin_headers)).json()
    add = AuditRepository.add

    def invalid_insert(repository, event):
        event.action = None
        add(repository, event)

    monkeypatch.setattr(AuditRepository, "add", invalid_insert)
    with pytest.raises(IntegrityError):
        await client.patch(
            f"{USERS}/{member['id']}/status", headers=admin_headers, json={"is_active": False},
        )
    profile = await client.get("/api/v1/auth/me", headers=headers)
    assert profile.status_code == 200
    assert profile.json()["is_active"] is True
    assert (await client.get(AUDIT, headers=admin_headers)).json() == before
