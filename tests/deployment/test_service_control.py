import pytest

from logwarden.deployment.contracts import CommandResult
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.service_control import CONTROL_SCRIPT, ServiceAction, ServiceControl, ServiceError
from logwarden.deployment.state import FailureCode
from tests.deployment.test_updates import UPGRADE, InstalledServer

pytestmark = pytest.mark.anyio
HEALTHY = "\n".join(f"{name}|running|healthy|0" for name in ("api", "postgres", "redis", "worker", "beat"))
STOPPED = HEALTHY.replace("running|healthy", "exited|none")
MIGRATION = "migrations|exited|none|0"
INVENTORY = "f" * 64


class ManagedServer(InstalledServer):
    state = HEALTHY
    migration = MIGRATION
    inventory = INVENTORY
    failure = 0

    async def execute(self, argv, *, timeout, stdin=None):
        if "inspect" in argv and "--format" in argv:
            assert "HostConfig.PortBindings" in argv[-4]
            return CommandResult(0, self.metadata(), "")
        if "/usr/bin/flock" not in argv:
            return await super().execute(argv, timeout=timeout, stdin=stdin)
        assert argv[-8].endswith(CONTROL_SCRIPT) and stdin is None
        assert ("sudo" in argv[-8]) == self.needs_sudo
        assert argv[-3] == "\n".join((self.api_id, self.postgres_id, "3" * 64))
        action, expected = argv[-2:]
        self.record(action)
        if self.failure:
            return CommandResult(self.failure, "private output", "sensitive error")
        if action != "status":
            if expected != self.inventory:
                return CommandResult(20, "", "")
            self.state = STOPPED if action == "stop" else HEALTHY
        return CommandResult(0, f"{self.inventory}\n{self.state}\n{self.migration}\n", "")


async def test_stop_and_start_reuse_verified_containers():
    remote = ManagedServer()
    control = ServiceControl(remote, UPGRADE)
    ready = await control.run()
    assert ready.ready and not ready.can_start and not ready.stopped
    idle = await control.run(ServiceAction.STOP, ready)
    assert idle.stopped and idle.can_start and not idle.ready
    assert await control.run(ServiceAction.START, idle) == ready
    assert remote.actions.count("identify") == 3 and not remote.open


@pytest.mark.parametrize("change", ["volume", "inventory", "api_id", "env_digest"])
async def test_stale_status_cannot_stop_a_different_installation(change):
    remote = ManagedServer()
    control = ServiceControl(remote, UPGRADE)
    ready = await control.run()
    setattr(remote, change, "9" * 64)
    with pytest.raises((ServiceError, SSHError)):
        await control.run(ServiceAction.STOP, ready)
    assert remote.state == HEALTHY


async def test_sudo_requires_consent_and_no_changes_without_snapshot():
    remote = ManagedServer()
    remote.needs_sudo = True
    with pytest.raises(SSHError) as error:
        await ServiceControl(remote, UPGRADE).run()
    assert error.value.code == FailureCode.DOCKER_CONFIRMATION_REQUIRED
    control = ServiceControl(remote, UPGRADE, allow_sudo=True)
    ready = await control.run()
    assert ready.ready
    for action in (ServiceAction.START, ServiceAction.STOP):
        with pytest.raises(ServiceError):
            await control.run(action)
    assert "start" not in remote.actions and "stop" not in remote.actions


async def test_running_migration_blocks_stop():
    remote = ManagedServer()
    remote.migration = "migrations|running|none|0"
    control = ServiceControl(remote, UPGRADE)
    snapshot = await control.run()
    assert not snapshot.can_stop
    with pytest.raises(ServiceError, match="migrations"):
        await control.run(ServiceAction.STOP, snapshot)
    assert "stop" not in remote.actions


async def test_failed_migration_blocks_start():
    remote = ManagedServer()
    remote.state = STOPPED
    remote.migration = "migrations|exited|none|1"
    control = ServiceControl(remote, UPGRADE)
    idle = await control.run()
    assert not idle.can_start and not idle.ready
    with pytest.raises(ServiceError):
        await control.run(ServiceAction.START, idle)
    assert "start" not in remote.actions


@pytest.mark.parametrize("output", [
    "sensitive error", HEALTHY.replace("api|", "worker|"), HEALTHY.replace("healthy", "unexpected"),
    HEALTHY.replace("running", "private output"), HEALTHY + "\n" + MIGRATION,
])
async def test_invalid_status_is_not_shown(output):
    remote = ManagedServer()
    remote.state = output
    with pytest.raises(ServiceError) as error:
        await ServiceControl(remote, UPGRADE).run()
    assert "sensitive" not in str(error.value) and "private" not in str(error.value)


@pytest.mark.parametrize("failure", [20, 51, 52, 53, 54, 55, 75, 255])
async def test_failed_commands_do_not_leak_server_output(failure):
    remote = ManagedServer()
    control = ServiceControl(remote, UPGRADE)
    ready = await control.run()
    remote.failure = failure
    with pytest.raises(ServiceError) as error:
        await control.run(ServiceAction.STOP, ready)
    assert "private" not in str(error.value) and "sensitive" not in str(error.value)
    assert not remote.open
