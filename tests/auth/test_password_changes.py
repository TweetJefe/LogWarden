import asyncio
import json
import logging
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from logwarden.auth.audit import logger
from logwarden.auth.dependencies import get_password_service
from logwarden.auth.repository import AuthRepository
from logwarden.auth.schemas import PasswordChange
from logwarden.db.database import settings
from logwarden.db.dependencies import get_session
from logwarden.main import app
from logwarden.users.dependencies import get_user_repository, get_user_service
from logwarden.users.enums import UserRole
from logwarden.users.models import User
from logwarden.users.schemas import UserCreate

pytestmark = pytest.mark.anyio
LOGIN = "/api/v1/auth/login"
ME = "/api/v1/auth/me"
CHANGE = f"{ME}/password"
USERS = "/api/v1/users"
MEMBER = {"username": "member", "password": "OriginalMemberPassword!"}
NEW_PASSWORD = "AnotherPassword123!"


def bearer(pair):
    return {"Authorization": f"Bearer {pair['access_token']}"}


def change_body(credentials):
    return {"current_password": credentials["password"], "new_password": NEW_PASSWORD}


async def assert_revoked(client, pair):
    assert (await client.get(ME, headers=bearer(pair))).status_code == 401
    body = {"refresh_token": pair["refresh_token"]}
    assert (await client.post("/api/v1/auth/refresh", json=body)).status_code == 401


@pytest.mark.parametrize("role", list(UserRole))
async def test_change_password_revokes_all_logins(client, credentials, pair, user, session, role):
    async with session.begin():
        await session.execute(update(User).where(User.id == user.id).values(role=role))
    other = (await client.post(LOGIN, json=credentials)).json()
    response = await client.patch(CHANGE, headers=bearer(pair), json=change_body(credentials))
    assert response.status_code == 204
    assert response.content == b""
    assert response.headers["cache-control"] == "no-store"
    await assert_revoked(client, pair)
    await assert_revoked(client, other)
    assert (await client.post(LOGIN, json=credentials)).status_code == 401
    fresh = await client.post(LOGIN, json={**credentials, "password": NEW_PASSWORD})
    assert fresh.status_code == 200
    assert (await client.get(ME, headers=bearer(fresh.json()))).json()["role"] == role
    async with session.begin():
        stored = await session.scalar(select(User.password_hash).where(User.id == user.id))
        assert stored.startswith("$argon2id$")


async def test_reset_requires_admin_password_and_only_revokes_target(
    client, admin_headers, credentials, user, caplog,
):
    caplog.set_level(logging.INFO, logger=logger.name)
    member = (await client.post(USERS, headers=admin_headers, json=MEMBER)).json()
    url = f"{USERS}/{member['id']}/password"
    pairs = [(await client.post(LOGIN, json=MEMBER)).json() for _ in range(2)]
    wrong = await client.patch(url, headers=admin_headers, json=change_body(MEMBER))
    assert wrong.status_code == 401
    assert (await client.get(ME, headers=bearer(pairs[0]))).status_code == 200
    reset = await client.patch(url, headers=admin_headers, json=change_body(credentials))
    assert reset.status_code == 204
    assert reset.content == b""
    assert reset.headers["cache-control"] == "no-store"
    for pair in pairs:
        await assert_revoked(client, pair)
    assert (await client.get(ME, headers=admin_headers)).status_code == 200
    assert (await client.post(LOGIN, json=MEMBER)).status_code == 401
    assert (await client.post(LOGIN, json={**MEMBER, "password": NEW_PASSWORD})).status_code == 200
    records = [r.getMessage() for r in caplog.records if r.name == logger.name]
    events = [json.loads(record) for record in records]
    event = next(e for e in events if e["event"] == "auth.password.reset")
    assert event["user_id"] == str(user.id)
    assert event["target_user_id"] == member["id"]
    for secret in (NEW_PASSWORD, credentials["password"], MEMBER["password"]):
        assert secret not in "\n".join(records)


async def test_admin_reset_rejects_self_and_unknown_user(client, admin_headers, user, credentials):
    for target, code in [(user.id, 403), (uuid4(), 404)]:
        response = await client.patch(
            f"{USERS}/{target}/password", headers=admin_headers, json=change_body(credentials),
        )
        assert response.status_code == code
    assert (await client.get(ME, headers=admin_headers)).status_code == 200


async def test_password_change_requires_valid_session(client, credentials):
    assert (await client.patch(CHANGE, json=change_body(credentials))).status_code == 401
    schema = (await client.get("/openapi.json")).json()
    assert schema["paths"][CHANGE]["patch"]["security"] == [{"BearerAuth": []}]


async def test_wrong_password_is_rate_limited_without_revocation(
    client, pair, credentials, monkeypatch,
):
    monkeypatch.setattr(settings, "login_account_limit", 1)
    headers = bearer(pair)
    body = {**change_body(credentials), "current_password": "wrong"}
    assert (await client.patch(CHANGE, headers=headers, json=body)).status_code == 401
    limited = await client.patch(CHANGE, headers=headers, json=body)
    assert limited.status_code == 429
    assert int(limited.headers["retry-after"]) > 0
    assert (await client.get(ME, headers=headers)).status_code == 200


async def test_password_validation_never_echoes_secrets(client, credentials, admin_headers):
    valid = change_body(credentials)
    assert PasswordChange(**valid).model_dump() == {}
    for url in (CHANGE, f"{USERS}/{uuid4()}/password"):
        for body in (
            {"new_password": NEW_PASSWORD},
            {**valid, "new_password": "x" * 14},
            {**valid, "new_password": "x" * 129},
            {**valid, "new_password": credentials["password"]},
            {**valid, "current_password": ""},
            {**valid, "role": "admin"},
        ):
            response = await client.patch(url, headers=admin_headers, json=body)
            assert response.status_code == 422
            assert response.json() == {"detail": "Invalid password change request"}
            assert response.headers["cache-control"] == "no-store"


async def test_password_and_sessions_roll_back_together(client, pair, credentials, monkeypatch):
    revoke = AuthRepository.revoke_active_sessions

    async def fail_after_revocation(repository, user_id):
        await revoke(repository, user_id)
        raise RuntimeError("Simulated failure")

    monkeypatch.setattr(AuthRepository, "revoke_active_sessions", fail_after_revocation)
    with pytest.raises(RuntimeError, match="Simulated failure"):
        await client.patch(CHANGE, headers=bearer(pair), json=change_body(credentials))
    assert (await client.get(ME, headers=bearer(pair))).status_code == 200
    assert (await client.post(LOGIN, json=credentials)).status_code == 200


async def test_parallel_password_changes_only_one_succeeds(
    client, credentials, auth_sessions, monkeypatch,
):
    async def independent_session():
        async with auth_sessions() as session:
            yield session

    monkeypatch.setitem(app.dependency_overrides, get_session, independent_session)
    passwords = get_password_service()
    async with auth_sessions() as session:
        service = get_user_service(get_user_repository(session), passwords)
        await service.create_user(UserCreate(**credentials))

    pairs = [(await client.post(LOGIN, json=credentials)).json() for _ in range(2)]
    barrier = asyncio.Barrier(2)
    hash_password = passwords.hash_password

    async def synchronized_hash(password):
        result = await hash_password(password)
        await barrier.wait()
        return result

    monkeypatch.setattr(passwords, "hash_password", synchronized_hash)

    async def change(index):
        body = {**change_body(credentials), "new_password": NEW_PASSWORD + str(index)}
        return await client.patch(CHANGE, headers=bearer(pairs[index]), json=body)

    async with asyncio.timeout(10):
        results = await asyncio.gather(change(0), change(1))
    assert sorted(response.status_code for response in results) == [204, 401]
    for index, result in enumerate(results):
        login = await client.post(LOGIN, json={**credentials, "password": NEW_PASSWORD + str(index)})
        assert login.status_code == (200 if result.status_code == 204 else 401)


async def test_reset_rechecks_admin_role_before_saving(
    client, admin_headers, credentials, user, session, monkeypatch,
):
    member = (await client.post(USERS, headers=admin_headers, json=MEMBER)).json()
    login = (await client.post(LOGIN, json=MEMBER)).json()
    passwords = get_password_service()
    hash_password = passwords.hash_password

    async def hash_during_demotion(password):
        result = await hash_password(password)
        async with session.begin():
            await session.execute(update(User).where(User.id == user.id).values(role=UserRole.VIEWER))
        return result

    monkeypatch.setattr(passwords, "hash_password", hash_during_demotion)
    response = await client.patch(
        f"{USERS}/{member['id']}/password", headers=admin_headers, json=change_body(credentials),
    )
    assert response.status_code == 403
    assert (await client.get(ME, headers=bearer(login))).status_code == 200
    assert (await client.post(LOGIN, json=MEMBER)).status_code == 200
