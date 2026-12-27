import secrets

import pytest

from logwarden.desktop.bridge import DesktopBridge
from logwarden.desktop.profiles import Profiles
from tests.e2e.model_server import REPORT_MODEL

pytestmark = pytest.mark.anyio


@pytest.fixture
async def admin(stack, tmp_path):
    client = DesktopBridge(Profiles(tmp_path))

    async def request(action, **kwargs):
        return await client.dispatch({"action": action, **kwargs})

    server = await request("save", server={"kind": "direct", "name": "Lab", "address": stack.url})
    try:
        await request("login", server=server, credentials=stack.credentials)
        yield request, client, server
    finally:
        await client.close()


async def test_manage_service_and_rule(admin):
    request, _, _ = admin
    service = await request("saveService", data={
        "name": "checkout", "environment": "production", "log_path": "checkout.jsonl",
    })
    key = service["id"]
    assert key in [item["id"] for item in (await request("services"))["items"]]
    assert await request("monitor", id=key)
    rule = await request("saveRule", serviceId=key, data={
        "name": "Errors", "status_code": 500, "threshold": 5, "window_seconds": 60,
    })
    await request("saveRule", serviceId=key, id=rule["id"], data={"is_enabled": False})
    assert (await request("rules", id=key))["items"][0]["is_enabled"] is False
    assert (await request("groups", id=key))["items"] == []
    await request("deleteRule", serviceId=key, id=rule["id"])
    assert (await request("rules", id=key))["items"] == []
    await request("deleteService", id=key)


async def test_manage_provider_and_profile_without_returning_secrets(admin):
    request, _, _ = admin
    provider = await request("saveProvider", data={
        "name": "Primary", "provider_type": "openrouter", "api_key": "router-test",
        "max_cost_per_run": "0.05",
    })
    key = provider["id"]
    assert provider["has_api_key"] and "api_key" not in provider
    assert "router-test" not in str(await request("providers"))
    updated = await request("saveProvider", id=key, data={"max_output_tokens_per_run": 4096})
    assert updated["has_api_key"] and updated["max_output_tokens_per_run"] == 4096
    assert (await request("checkProvider", id=key))["status"] == "ok"
    assert REPORT_MODEL in str(await request("catalog", id=key))
    profile = await request("saveProfile", data={
        "name": "Analyst", "provider_id": key, "model_name": REPORT_MODEL,
    })
    assert profile in await request("modelProfiles")
    order = ["vendor/backup:free", "openrouter/free"]
    changed = await request("saveProfile", id=profile["id"], data={
        "model_name": "vendor/busy:free", "free_fallback_models": order,
    })
    assert changed in await request("modelProfiles")
    option = next(row for row in await request("profiles") if row["id"] == profile["id"])
    assert option["free_fallback_models"] == order and "api_key" not in option
    assert await request("usage", period="month")
    await request("deleteProfile", id=profile["id"])
    await request("deleteProvider", id=key)


async def test_administration_permissions_and_session_invalidation(admin):
    request, client, server = admin
    credentials = {"username": "colleague", "password": secrets.token_urlsafe(24)}
    member = await request("createUser", data=credentials)
    key = member["id"]
    me = (await request("session"))["user"]["id"]
    assert await client.handle({"action": "setActive", "id": me, "data": {"is_active": False}}) == {"error": "denied"}
    assert (await request("setRole", id=key, data={"role": "engineer"}))["role"] == "engineer"
    assert (await request("users", search="colleague"))["items"][0]["id"] == key
    assert (await request("audit"))["items"]
    await request("logout")
    await request("login", server=server, credentials=credentials)
    assert await request("services")
    for action in ("users", "saveService", "providers", "audit"):
        assert await client.handle({"action": action}) == {"error": "denied"}
    session = (await request("sessions"))["items"][0]
    assert session["is_current"]
    await request("revoke", session=session)
    assert await request("session") is None
    await request("login", server=server, credentials=credentials)
    new_password = secrets.token_urlsafe(24)
    await request("password", data={"current_password": credentials["password"], "new_password": new_password})
    assert await request("session") is None
    await request("login", server=server, credentials={"username": credentials["username"], "password": new_password})
