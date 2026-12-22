import json
from unittest.mock import AsyncMock

import pytest

from logwarden.deployment.configuration import PREPARE_ENVIRONMENT
from logwarden.deployment.contracts import CommandResult
from logwarden.deployment.engine import SSHDeploymentEngine
from logwarden.deployment.state import ConfigurationStatus, DeploymentState, DeploymentStatus, DeploymentStep, FailureCode
from logwarden.deployment.updates import INSPECT_FORMAT, UPDATE, version_parts
from logwarden.desktop.deployment_progress import describe
from logwarden.users.enums import AdminBootstrapStatus
from tests.deployment.test_engine import PLAN, VERSION, Server

pytestmark = pytest.mark.anyio
PROJECT = "logwarden-" + "a" * 16
UPGRADE = PLAN.model_copy(update={"update_existing": True})


class InstalledServer(Server):
    def __init__(self, api=None):
        super().__init__(api)
        self.version = "0.0.9"
        self.active_digest = "d" * 64
        self.api_id = "1" * 64
        self.postgres_id = "2" * 64
        self.volume = PROJECT + "_postgres_data"
        self.root = UPGRADE.install_dir
        self.project = PROJECT
        self.address = "127.0.0.1"
        self.update_exit = 0
        self.env_exit = 0
        self.env_digest = "e" * 64
        self.replace_db = False

    def metadata(self):
        lines = []
        for service, identifier, port, internal in (
            ("api", self.api_id, 8000, 8000),
            ("postgres", self.postgres_id, 15432, 5432),
            ("redis", "3" * 64, 16379, 6379),
        ):
            bindings = {f"{internal}/tcp": [{"HostIp": self.address, "HostPort": str(port)}]}
            lines.append("\t".join((
                identifier, self.project, service, f"{self.root}/releases/{self.version}-{self.active_digest}",
                json.dumps(bindings), self.volume if service == "postgres" else "",
            )))
        return "\n".join(lines) + "\n"

    async def execute(self, argv, *, timeout, stdin=None):
        if argv[0] == "awk" and argv[1] == "-v":
            return CommandResult(0, "8000\n15432\n16379\nchecked\n", "")
        if PREPARE_ENVIRONMENT in argv:
            assert argv[-1] in ("identify", "verify")
            if argv[-1] == "identify":
                self.record("identify")
                return CommandResult(self.env_exit, PROJECT + "\n" + self.env_digest + "\n", "sensitive")
        if INSPECT_FORMAT in argv:
            assert ("-n" in argv) == self.needs_sudo
            self.record("inspect")
            return CommandResult(0, self.metadata(), "")
        if UPDATE in argv:
            assert "/usr/bin/flock" in argv and timeout == 1200
            assert PROJECT in argv and f"{self.root}/releases/{VERSION}-{self.digest}" in argv
            assert "\n".join((self.api_id, self.postgres_id, "3" * 64)) in argv
            self.record("update")
            self.version = VERSION
            self.active_digest = self.digest
            self.api_id = "4" * 64
            if self.replace_db:
                self.postgres_id = "5" * 64
            return CommandResult(self.update_exit, "", "sensitive")
        return await super().execute(argv, timeout=timeout, stdin=stdin)


async def deploy(remote, confirm=None, **options):
    return await SSHDeploymentEngine(remote).deploy(
        UPGRADE, confirm=confirm or AsyncMock(return_value=True), on_progress=list().append, **options,
    )


@pytest.mark.parametrize("sudo", [False, True])
async def test_upgrade_verifies_release_and_reuses_configuration_and_admin(api_server, sudo):
    remote = InstalledServer(api_server)
    remote.needs_sudo = sudo
    confirm = AsyncMock(return_value=True)
    docker = AsyncMock(return_value=True)
    admin = AsyncMock()
    result = await deploy(remote, confirm, confirm_docker=docker, request_admin=admin)
    assert result.status == DeploymentStatus.SUCCEEDED and result.step == DeploymentStep.VERIFY
    assert result.configuration == ConfigurationStatus.REUSED and result.admin == AdminBootstrapStatus.EXISTING
    assert result.diagnostics.busy_ports == (8000, 15432, 16379)
    assert remote.actions.count("update") == 1 and remote.actions.count("inspect") == 3
    assert not set(remote.actions).intersection({"configure", "up", "admin_create"})
    assert not remote.open and api_server.paths == ["/health", "/ready"]
    assert docker.await_count == int(sudo)
    admin.assert_not_awaited()
    review = confirm.await_args.args[0]
    assert "0.0.9" in describe(review) and VERSION in describe(review) and "\u0440\u0435\u0437\u0435\u0440\u0432\u043d\u0443\u044e" in describe(review)
    assert DeploymentState.model_validate_json(result.model_dump_json()) == result


@pytest.mark.parametrize(("field", "value", "code"), [
    ("version", "999.0.0", FailureCode.DOWNGRADE_BLOCKED),
    ("version", "2.0.0-beta", FailureCode.VERSION_UNSUPPORTED),
    ("volume", "other_data", FailureCode.INSTALLATION_MISMATCH),
    ("root", "/srv/unrelated", FailureCode.INSTALLATION_MISMATCH),
    ("address", "0.0.0.0", FailureCode.INSTALLATION_MISMATCH),
    ("project", "unrelated", FailureCode.INSTALLATION_MISMATCH),
    ("env_exit", 20, FailureCode.CONFIGURATION_CONFLICT),
    ("env_exit", 21, FailureCode.PERMISSION_DENIED),
])
async def test_wrong_installation_never_reaches_confirmation(field, value, code):
    remote = InstalledServer()
    setattr(remote, field, value)
    confirm = AsyncMock(return_value=True)
    result = await deploy(remote, confirm)
    assert result.failure == code and result.step == DeploymentStep.DIAGNOSTICS
    assert "sftp" not in remote.actions and "update" not in remote.actions
    confirm.assert_not_awaited()


async def test_same_version_is_a_read_only_check():
    remote = InstalledServer()
    remote.version = "v" + VERSION
    confirm = AsyncMock()
    result = await deploy(remote, confirm)
    assert result.status == DeploymentStatus.UP_TO_DATE and not result.failure
    assert remote.actions == ["connect", "diagnostics", "identify", "inspect"]
    confirm.assert_not_awaited()
    assert version_parts("1.10.0") > version_parts("1.9.9")


@pytest.mark.parametrize("sudo", [False, True])
async def test_declined_update_does_not_change_server(sudo):
    remote = InstalledServer()
    remote.needs_sudo = sudo
    confirm = AsyncMock(return_value=False)
    result = await deploy(remote, confirm, confirm_docker=AsyncMock(return_value=False))
    assert result.status == DeploymentStatus.CANCELLED
    assert "sftp" not in remote.actions and "update" not in remote.actions
    assert confirm.await_count == int(not sudo)


@pytest.mark.parametrize("field", ["api_id", "env_digest"])
async def test_recheck_prevents_overwriting_a_newer_deployment(field):
    remote = InstalledServer()

    async def approve(state):
        setattr(remote, field, "c" * 64)
        return True

    result = await deploy(remote, approve)
    assert result.failure == FailureCode.INSTALLATION_MISMATCH and "update" not in remote.actions


@pytest.mark.parametrize(("code", "failure"), [
    (20, FailureCode.INSTALLATION_MISMATCH),
    (21, FailureCode.CONFIGURATION_CONFLICT),
    (22, FailureCode.UPDATE_BUILD_FAILED),
    (23, FailureCode.SERVICE_START_FAILED),
    (24, FailureCode.UPDATE_MIGRATION_FAILED),
    (75, FailureCode.UPDATE_BUSY),
])
async def test_update_failure_does_not_continue(code, failure):
    remote = InstalledServer()
    remote.update_exit = code
    result = await deploy(remote)
    assert result.step == DeploymentStep.START_SERVICES and result.failure == failure
    assert "sensitive" not in result.model_dump_json()
    assert remote.actions[-1] == "update" and not remote.open


async def test_replaced_database_is_not_accepted():
    remote = InstalledServer()
    remote.replace_db = True
    result = await deploy(remote)
    assert result.failure == FailureCode.INSTALLATION_MISMATCH and "admin_check" not in remote.actions


async def test_missing_admin_does_not_trigger_bootstrap():
    remote = InstalledServer()
    remote.has_admin = False
    prompt = AsyncMock()
    result = await deploy(remote, request_admin=prompt)
    assert result.failure == FailureCode.ADMIN_RECOVERY_REQUIRED
    assert "admin_create" not in remote.actions
    prompt.assert_not_awaited()
