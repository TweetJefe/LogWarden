import asyncio
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from logwarden.deployment.contracts import CommandResult
from logwarden.deployment.diagnostics import ServerDiagnostics
from logwarden.deployment.docker import DockerPreparation
from logwarden.deployment.docker_install import ENGINE_PACKAGES, DockerAction
from logwarden.deployment.docker_runtime import DockerRuntime
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.schemas import DeploymentPlan, ServerTarget
from logwarden.deployment.state import (
    ConfigurationStatus,
    DeploymentState,
    DeploymentStatus,
    DeploymentStep,
    FailureCode,
    InvalidDeploymentTransition,
)

pytestmark = pytest.mark.anyio
SOCKET = "/var/run/docker.sock"
DOCKER = ("/usr/bin/docker", "--host", "unix:///var/run/docker.sock")
SUDO = ("/usr/bin/sudo", "-n", "-H", "--")


def preparing(distribution="debian", version="12", uid=1000):
    plan = DeploymentPlan(server=ServerTarget(host="node", username="operator"), version="v1")
    diagnostics = ServerDiagnostics(
        plan=plan, distribution=distribution, version=version, architecture="x86_64",
        memory_bytes=4 * 1024**3, memory_available_bytes=1024**3, disk_free_bytes=12 * 1024**3, uid=uid,
        install_dir=plan.install_dir, install_writable=True, busy_ports=(),
    )
    state = DeploymentState(plan=plan).start().complete_step(DeploymentStep.CONNECT)
    return state.complete_diagnostics(diagnostics).confirm()


class Remote:
    def __init__(self, *, installed=True, socket=True, writable=True, compose="v2.29.2"):
        self.installed = installed
        self.other_cli = False
        self.socket = socket
        self.writable = writable
        self.compose = compose
        self.versions = "29.5.3 29.5.3"
        self.sudo = True
        self.distro_package = False
        self.install_code = 0
        self.after_install = "5.1.4"
        self.commands = []
        self.installs = []

    async def execute(self, argv, *, timeout):
        self.commands.append(argv)
        sudo = argv[:4] == SUDO
        command = argv[4:] if sudo else argv
        if command == ("sh", "-c", "command -v docker || exit 1"):
            return CommandResult(int(not self.other_cli), "/opt/docker" if self.other_cli else "", "")
        if command == ("test", "-x", "/usr/bin/docker"):
            return CommandResult(int(not self.installed), "", "")
        if command == ("test", "-S", SOCKET):
            return CommandResult(int(not self.socket), "", "")
        if command == ("test", "-w", SOCKET):
            return CommandResult(int(not self.writable), "", "")
        if command == ("/usr/bin/true",):
            assert sudo
            return CommandResult(int(not self.sudo), "", "private sudo error")
        if command[0] == "dpkg-query":
            return CommandResult(int(not self.distro_package), "install ok installed" if self.distro_package else "", "")
        if command[0] == "/bin/sh":
            assert timeout == 600
            self.installs.append(argv)
            self.installed = self.socket = True
            self.compose = self.after_install
            return CommandResult(self.install_code, "", "private apt error")
        assert command[:3] == DOCKER
        assert sudo or self.writable
        if command[3:] == ("version", "--format", "{{.Client.Version}} {{.Server.Version}}"):
            return CommandResult(int(self.versions is None), self.versions or "", "private daemon error")
        assert command[3:] == ("compose", "version", "--short")
        return CommandResult(int(self.compose is None), self.compose or "", "private compose error")


async def test_ready_docker_is_reused_and_preserved():
    remote = Remote()
    confirm = AsyncMock()
    state = preparing()
    ready = await DockerPreparation(remote).run(state, confirm=confirm)
    assert ready.step == DeploymentStep.CONFIGURE and ready.status == DeploymentStatus.RUNNING
    assert ready.docker.engine_version == "29.5.3" and ready.docker.compose_version == "v2.29.2"
    assert ready.docker.command == DOCKER
    assert ready.id == state.id and ready.diagnostics == state.diagnostics
    assert ready.complete_configuration(ConfigurationStatus.REUSED).docker == ready.docker
    assert DeploymentState.model_validate_json(ready.model_dump_json()) == ready
    assert not remote.installs and all(cmd[0] != "/usr/bin/sudo" for cmd in remote.commands)
    confirm.assert_not_awaited()


@pytest.mark.parametrize(("distribution", "version", "suite", "uid"), [
    ("debian", "12", "bookworm", 0), ("debian", "13", "trixie", 1000),
    ("ubuntu", "22.04", "jammy", 1000), ("ubuntu", "24.04", "noble", 0),
])
async def test_install_requires_explicit_approval_and_rechecks(distribution, version, suite, uid):
    remote = Remote(installed=False, socket=False)
    state = preparing(distribution, version, uid)

    async def approve(request):
        assert request.plan == state.plan and request.packages == ENGINE_PACKAGES
        assert request.action == DockerAction.INSTALL_ENGINE and request.configure_repository
        assert request.use_sudo == bool(uid)
        assert request.prerequisites == ("ca-certificates", "curl")
        assert not remote.installs and all(cmd[0] != "/usr/bin/sudo" for cmd in remote.commands)
        return True

    ready = await DockerPreparation(remote).run(state, confirm=approve)
    assert ready.docker.compose_version == "5.1.4" and ready.docker.use_sudo == bool(uid)
    assert ready.step == DeploymentStep.CONFIGURE
    install, = remote.installs
    assert (install[:4] == SUDO) == bool(uid)
    assert install[-7:] == (distribution, suite, *ENGINE_PACKAGES)
    script = install[install.index("-c") + 1]
    assert "signed-by=" in script and "--no-remove" in script and "systemctl start docker" in script
    assert remote.commands[-1] == (*ready.docker.command, "compose", "version", "--short")


@pytest.mark.parametrize(("distribution", "version", "distro_package", "package"), [
    ("debian", "12", False, "docker-compose-plugin"),
    ("debian", "13", True, "docker-compose"),
    ("ubuntu", "24.04", True, "docker-compose-v2"),
])
async def test_missing_compose_only_installs_matching_plugin(distribution, version, distro_package, package):
    remote = Remote(compose=None)
    remote.distro_package = distro_package
    confirm = AsyncMock(return_value=True)
    ready = await DockerPreparation(remote).run(preparing(distribution, version), confirm=confirm)
    request = confirm.await_args.args[0]
    assert request.action == DockerAction.INSTALL_COMPOSE and request.packages == (package,)
    assert not request.configure_repository
    install, = remote.installs
    assert install[:4] == SUDO and install[-1] == package
    assert "systemctl" not in str(install) and "curl" not in str(install)
    assert ready.docker.command == DOCKER and ready.docker.compose_version == "5.1.4"
    assert sum(cmd[-1] == "--short" for cmd in remote.commands) == 2


@pytest.mark.parametrize("options", [
    {"installed": False, "socket": False}, {"writable": False}, {"compose": None},
])
async def test_no_implicit_consent_or_elevation(options):
    remote = Remote(**options)
    preparation = DockerPreparation(remote)
    state = preparing()
    assert (await preparation.run(state)).failure == FailureCode.DOCKER_CONFIRMATION_REQUIRED
    for answer in (False, None, "yes", 1):
        refused = await preparation.run(state, confirm=AsyncMock(return_value=answer))
        assert refused.status == DeploymentStatus.CANCELLED
        assert refused.docker is None and refused.failure is None
    assert not remote.installs and all(cmd[0] != "/usr/bin/sudo" for cmd in remote.commands)


async def test_nonstandard_docker_path_is_not_overwritten():
    remote = Remote(installed=False, socket=False)
    remote.other_cli = True
    confirm = AsyncMock(return_value=True)
    state = await DockerPreparation(remote).run(preparing(), confirm=confirm)
    assert state.failure == FailureCode.DOCKER_UNAVAILABLE
    confirm.assert_not_awaited()


async def test_sudo_access_is_explicit_and_never_changes_groups():
    remote = Remote(writable=False)
    confirm = AsyncMock(return_value=True)
    ready = await DockerPreparation(remote).run(preparing(), confirm=confirm)
    request = confirm.await_args.args[0]
    assert request.action == DockerAction.USE_SUDO and not request.packages
    assert ready.docker.command == (*SUDO, "/usr/bin/docker", *DOCKER[1:])
    assert not remote.installs


@pytest.mark.parametrize(("attribute", "value", "code"), [
    ("socket", False, FailureCode.DOCKER_UNAVAILABLE),
    ("installed", False, FailureCode.DOCKER_UNAVAILABLE),
    ("versions", None, FailureCode.DOCKER_UNAVAILABLE),
    ("versions", "27.1.2 27.1.2", FailureCode.DOCKER_INCOMPATIBLE),
    ("versions", "23.1.0 28.1.0", FailureCode.DOCKER_INCOMPATIBLE),
    ("versions", "28.0.0 28.0.0-rc.1", FailureCode.COMMAND_FAILED),
    ("versions", "private data", FailureCode.COMMAND_FAILED),
    ("versions", "", FailureCode.COMMAND_FAILED),
    ("compose", "1.29.2", FailureCode.DOCKER_INCOMPATIBLE),
    ("compose", "2.19.9", FailureCode.DOCKER_INCOMPATIBLE),
    ("compose", "private compose error", FailureCode.DOCKER_INCOMPATIBLE),
    ("compose", "", FailureCode.DOCKER_INCOMPATIBLE),
])
async def test_incompatible_or_broken_docker_is_never_replaced(attribute, value, code):
    remote = Remote()
    setattr(remote, attribute, value)
    confirm = AsyncMock(return_value=True)
    failed = await DockerPreparation(remote).run(preparing(), confirm=confirm)
    assert failed.failure == code and failed.docker is None
    assert "private" not in failed.model_dump_json() and not remote.installs
    confirm.assert_not_awaited()


@pytest.mark.parametrize(("attribute", "value", "code"), [
    ("sudo", False, FailureCode.PERMISSION_DENIED),
    ("install_code", 100, FailureCode.DOCKER_INSTALL_FAILED),
    ("after_install", None, FailureCode.DOCKER_INSTALL_FAILED),
    ("after_install", "2.7.0", FailureCode.DOCKER_INCOMPATIBLE),
    ("versions", None, FailureCode.DOCKER_UNAVAILABLE),
])
async def test_installation_failures_stop_without_leaking_output(attribute, value, code):
    remote = Remote(installed=False, socket=False)
    setattr(remote, attribute, value)
    failed = await DockerPreparation(remote).run(preparing(), confirm=AsyncMock(return_value=True))
    assert failed.failure == code and failed.step == DeploymentStep.PREPARE_DOCKER
    assert failed.docker is None and "private" not in failed.model_dump_json()
    assert len(remote.installs) == (0 if attribute == "sudo" else 1)


async def test_docker_checks_require_confirmation_and_matching_plan():
    state = preparing()
    remote = Remote()
    with pytest.raises(InvalidDeploymentTransition):
        await DockerPreparation(remote).run(state.cancel())
    assert not remote.commands
    runtime = DockerRuntime(
        plan=state.plan.model_copy(update={"api_port": 9000}), client_version="28.1.0",
        engine_version="28.0.0", compose_version="2.20.0", use_sudo=False,
    )
    with pytest.raises(InvalidDeploymentTransition):
        state.complete_docker(runtime)
    for docker in (None, runtime):
        with pytest.raises(ValidationError):
            DeploymentState.model_validate(state.model_dump() | {"step": "configure", "docker": docker})


async def test_transport_timeout_is_preserved_and_task_cancellation_propagates():
    remote = AsyncMock()
    remote.execute.side_effect = SSHError(FailureCode.TIMEOUT)
    assert (await DockerPreparation(remote).run(preparing())).failure == FailureCode.TIMEOUT
    remote.execute.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await DockerPreparation(remote).run(preparing())
