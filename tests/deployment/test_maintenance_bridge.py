import asyncio

import pytest

from logwarden.desktop.bridge import DesktopBridge
from logwarden.desktop.profiles import Profiles
from tests.deployment.test_backups import CHECKSUM, IDENTIFIER, Remote as BackupServer, metadata
from tests.deployment.test_engine import PLAN, Server
from tests.deployment.test_service_control import HEALTHY, STOPPED, ManagedServer
from tests.deployment.test_uninstall import Remote as UninstallServer
from tests.deployment.test_updates import InstalledServer

pytestmark = pytest.mark.anyio


@pytest.fixture
async def begin(tmp_path, monkeypatch):
    client = DesktopBridge(Profiles(tmp_path))
    profile = await client.dispatch({"action": "save", "server": {
        "name": "Lab", "kind": "ssh", "server": PLAN.server.model_dump(),
        "private_key": str(tmp_path / "key"), "install_dir": PLAN.install_dir, "api_port": PLAN.api_port,
    }})

    async def start(remote, operation, **options):
        monkeypatch.setattr("logwarden.desktop.maintenance_job.AsyncSSHConnector", lambda **kwargs: remote)
        view = await client.dispatch({
            "action": "begin", "operation": operation, "server": profile, "passphrase": "not-echoed", **options,
        })
        assert view["serverId"] == profile["id"]
        return client

    try:
        yield start
    finally:
        await client.close()


async def wait(client):
    async with asyncio.timeout(8):
        while True:
            view = await client.dispatch({"action": "maintenance"})
            assert "not-echoed" not in str(view)
            if view["status"] != "running":
                return view
            await asyncio.sleep(0.01)


async def test_install_requires_separate_admin_credentials(begin, api_server):
    remote = Server(api_server)
    remote.has_admin = False
    client = await begin(remote, "install")
    preview = await wait(client)
    assert preview["status"] == "confirm"
    await client.dispatch({"action": "reply", "token": preview["token"], "approve": True})
    admin = await wait(client)
    assert admin["status"] == "admin" and admin["token"] != preview["token"]
    assert not remote.has_admin
    credentials = {"username": "first_admin", "password": "Example password 119"}
    await client.dispatch({"action": "reply", "token": admin["token"], "approve": True, "credentials": credentials})
    result = await wait(client)
    assert result["status"] == "succeeded", result
    assert remote.has_admin and not remote.open
    assert credentials["password"] not in str(result) and credentials["username"] not in str(result)


async def test_service_control_requires_current_prompt(begin):
    remote = ManagedServer()
    client = await begin(remote, "stop")
    view = await wait(client)
    assert view["status"] == "confirm" and remote.state == HEALTHY
    assert await client.handle({"action": "reply", "token": "old", "approve": True}) == {"error": "input"}
    assert await client.handle({"action": "remove", "server": {}}) == {"error": "input"}
    reply = {"action": "reply", "token": view["token"], "approve": True}
    await client.dispatch(reply)
    assert await client.handle(reply) == {"error": "input"}
    result = await wait(client)
    assert result["status"] == "succeeded" and result["canStart"] and remote.state == STOPPED
    assert len(result["containers"]) >= 5


@pytest.mark.parametrize("operation", ["restore", "purge", "uninstall"])
async def test_removal_and_restore_require_typed_confirmation(begin, operation):
    remote = BackupServer() if operation == "restore" else UninstallServer()
    remote.response = metadata()
    client = await begin(remote, operation, backupId=IDENTIFIER)
    view = await wait(client)
    assert view["status"] == "confirm" and view["phrase"]
    assert CHECKSUM not in str(view) and remote.env_digest not in str(view)
    request = {"action": "reply", "token": view["token"]}
    assert await client.handle(dict(request, approve=True, phrase="wrong")) == {"error": "input"}
    await client.dispatch(dict(request, approve=False))
    assert (await wait(client))["status"] == "cancelled"
    assert not {"keep", "restore", "purge"}.intersection(remote.actions)


async def test_backup_list_excludes_digests(begin):
    remote = BackupServer()
    remote.response = metadata()
    view = await wait(await begin(remote, "list"))
    assert view["status"] == "succeeded"
    assert view["backups"][0]["id"] == IDENTIFIER
    assert CHECKSUM not in str(view) and remote.env_digest not in str(view)


@pytest.mark.parametrize(("operation", "server"), [("install", Server), ("update", InstalledServer)])
async def test_declined_deployment_closes_connection(begin, operation, server):
    remote = server()
    client = await begin(remote, operation)
    view = await wait(client)
    assert view["status"] == "confirm", view
    assert view["total"] > view["done"]
    await client.dispatch({"action": "reply", "token": view["token"], "approve": False})
    assert (await wait(client))["status"] == "cancelled"
    assert not remote.open and "upload" not in remote.actions
