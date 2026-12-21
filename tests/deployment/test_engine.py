import asyncio
import hashlib
import tomllib
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest

from logwarden.deployment.bundle import SOURCE_ROOT
from logwarden.deployment.compose import CHECK_RELEASE
from logwarden.deployment.configuration import PREPARE_ENVIRONMENT
from logwarden.deployment.contracts import CommandResult, DeploymentEngine
from logwarden.deployment.diagnostics import DiagnosticIssue, ResourceTargets
from logwarden.deployment.docker_install import DockerAction
from logwarden.deployment.engine import SSHDeploymentEngine
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.schemas import DeploymentPlan, ServerTarget
from logwarden.deployment.state import DeploymentStatus, DeploymentStep, FailureCode
from logwarden.deployment.upload import PUBLISH
from logwarden.users.enums import AdminBootstrapStatus
from logwarden.users.schemas import UserCreate

pytestmark = pytest.mark.anyio
VERSION = tomllib.loads((SOURCE_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
PLAN = DeploymentPlan(server=ServerTarget(host="node", username="operator"), version=VERSION)


class Server:
    def __init__(self):
        self.open = False
        self.connections = []
        self.actions = []
        self.fail_at = None
        self.needs_sudo = False
        self.has_admin = True

    def record(self, action):
        assert self.open
        self.actions.append(action)
        if self.fail_at == action:
            raise SSHError(FailureCode.CONNECTION)

    @asynccontextmanager
    async def connect(self, target):
        self.connections.append(target)
        self.open = True
        try:
            self.record("connect")
            yield self
        finally:
            self.open = False

    async def upload(self, content, destination, *, mode):
        self.record("sftp")
        assert mode == 0o600
        self.digest = hashlib.sha256(content).hexdigest()

    async def execute(self, argv, *, timeout, stdin=None):
        name = argv[0]
        if name == "test":
            if argv[1] == "-w":
                return CommandResult(int(self.needs_sudo), "", "")
            return CommandResult(0, "", "")
        if name == "uname":
            self.record("diagnostics")
            output = "Linux x86_64"
        elif name == "cat":
            output = "ID=debian\nVERSION_ID=12"
        elif name == "awk":
            output = "4194304\n2097152" if argv[-1] == "/proc/meminfo" else "checked"
        elif name == "id":
            output = "1000"
        elif name == "realpath":
            output = argv[-1]
        elif name == "sh":
            output = "writable\nAvail\n10737418240"
        elif argv[-1] == "/usr/bin/true":
            self.record("sudo")
            output = ""
        elif "version" in argv:
            if "--short" in argv:
                output = "5.1.4"
            else:
                self.record("docker")
                output = "29.5.3 29.5.3"
        elif PREPARE_ENVIRONMENT in argv:
            self.record("check_env" if argv[-1] == "verify" else "configure")
            output = "reused" if argv[-1] == "verify" else "created"
        elif PUBLISH in argv:
            self.record("publish")
            assert argv[-1] == self.digest
            output = "verified"
        elif CHECK_RELEASE in argv:
            self.record("check_release")
            output = ""
        elif "config" in argv:
            self.record("config")
            output = ""
        elif "up" in argv:
            self.record("up")
            output = ""
        elif "ps" in argv:
            self.record("ps")
            output = "\n".join(f"{service}|running|healthy|0" for service in ("api", "worker", "beat", "postgres", "redis"))
            output += "\nmigrations|exited||0"
        elif "bootstrap-admin" in argv:
            if "--check" in argv:
                self.record("admin_check")
                assert stdin is None
                output = "existing" if self.has_admin else "required"
            else:
                self.record("admin_create")
                assert stdin and not self.has_admin
                self.has_admin = True
                output = "created"
        elif name == "/bin/rm":
            self.record("cleanup")
            output = ""
        else:
            pytest.fail(f"Unexpected command {name}")
        return CommandResult(0, output + "\n", "sensitive-output")


async def test_single_session_reports_real_steps_up_to_verification():
    remote = Server()
    progress = []
    confirm = AsyncMock(return_value=True)
    confirm_docker = AsyncMock()
    engine: DeploymentEngine = SSHDeploymentEngine(remote, targets=ResourceTargets(memory_bytes=8 * 1024**3))
    result = await engine.deploy(PLAN, confirm=confirm, on_progress=progress.append, confirm_docker=confirm_docker)
    assert remote.connections == [PLAN.server] and not remote.open
    assert remote.actions == [
        "connect", "diagnostics", "docker", "configure", "check_env", "sftp", "publish",
        "check_env", "check_release", "config", "up", "ps", "check_env", "check_release", "admin_check",
    ]
    assert [state.step for state in progress] == [
        DeploymentStep.CONNECT, DeploymentStep.DIAGNOSTICS, DeploymentStep.DIAGNOSTICS,
        DeploymentStep.PREPARE_DOCKER, DeploymentStep.CONFIGURE, DeploymentStep.UPLOAD,
        DeploymentStep.START_SERVICES, DeploymentStep.BOOTSTRAP, DeploymentStep.VERIFY,
    ]
    confirm.assert_awaited_once_with(progress[2])
    assert progress[2].status == DeploymentStatus.AWAITING_CONFIRMATION
    assert progress[2].diagnostics.warnings == (DiagnosticIssue.LOW_MEMORY,)
    confirm_docker.assert_not_awaited()
    assert result is progress[-1] and result.status == DeploymentStatus.RUNNING
    assert result.services and result.release.sha256 == remote.digest
    assert result.admin == AdminBootstrapStatus.EXISTING
    assert all(state.id == result.id and "sensitive" not in state.model_dump_json() for state in progress)


@pytest.mark.parametrize("answer", [False, None, "yes", 1])
async def test_only_explicit_confirmation_can_start_installation(answer):
    remote = Server()
    progress = []
    result = await SSHDeploymentEngine(remote).deploy(
        PLAN, confirm=AsyncMock(return_value=answer), on_progress=progress.append,
    )
    assert result.status == DeploymentStatus.CANCELLED and result is progress[-1]
    assert remote.actions == ["connect", "diagnostics"] and not remote.open


@pytest.mark.parametrize("answer", [False, True])
async def test_separate_docker_consent(answer):
    remote = Server()
    remote.needs_sudo = True
    approve = AsyncMock(return_value=answer)
    result = await SSHDeploymentEngine(remote).deploy(
        PLAN, confirm=AsyncMock(return_value=True), on_progress=list().append, confirm_docker=approve,
    )
    assert approve.await_args.args[0].action == DockerAction.USE_SUDO
    assert ("sudo" in remote.actions) == answer
    assert ("up" in remote.actions) == answer
    assert (result.status == DeploymentStatus.CANCELLED) != answer
    assert not remote.open


@pytest.mark.parametrize(("action", "step"), [
    ("connect", DeploymentStep.CONNECT), ("diagnostics", DeploymentStep.DIAGNOSTICS),
    ("docker", DeploymentStep.PREPARE_DOCKER), ("configure", DeploymentStep.CONFIGURE),
    ("sftp", DeploymentStep.UPLOAD), ("publish", DeploymentStep.UPLOAD),
    ("up", DeploymentStep.START_SERVICES), ("ps", DeploymentStep.START_SERVICES),
    ("admin_check", DeploymentStep.BOOTSTRAP),
])
async def test_first_transport_error_preserves_step_and_closes_connection(action, step):
    remote = Server()
    remote.fail_at = action
    confirm = AsyncMock(return_value=True)
    progress = []
    result = await SSHDeploymentEngine(remote).deploy(PLAN, confirm=confirm, on_progress=progress.append)
    assert result.step == step and result.failure == FailureCode.CONNECTION
    assert result is progress[-1] and not remote.open
    assert remote.actions[-1] == ("cleanup" if action in ("sftp", "publish") else action)
    assert confirm.await_count == int(action not in ("connect", "diagnostics"))


async def test_missing_local_sources_do_not_change_server(tmp_path):
    remote = Server()
    result = await SSHDeploymentEngine(remote, source_root=tmp_path).deploy(
        PLAN, confirm=AsyncMock(return_value=True), on_progress=list().append,
    )
    assert result.failure == FailureCode.BUNDLE_INVALID
    assert remote.actions == ["connect", "diagnostics"] and not remote.open


async def test_task_cancellation_closes_session_and_propagates():
    remote = Server()
    progress = []
    confirm = AsyncMock(side_effect=asyncio.CancelledError)
    with pytest.raises(asyncio.CancelledError):
        await SSHDeploymentEngine(remote).deploy(PLAN, confirm=confirm, on_progress=progress.append)
    assert not remote.open and progress[-1].status == DeploymentStatus.CANCELLED
    assert remote.actions == ["connect", "diagnostics"]


async def test_first_admin_can_be_supplied_in_the_same_session():
    remote = Server()
    remote.has_admin = False
    progress = []
    credentials = UserCreate(username="first_admin", password="Example password 119")
    prompt = AsyncMock(return_value=credentials)
    engine = SSHDeploymentEngine(remote)
    state = await engine.deploy(
        PLAN, confirm=AsyncMock(return_value=True), on_progress=progress.append, request_admin=prompt,
    )
    assert state.step == DeploymentStep.VERIFY and state.admin == AdminBootstrapStatus.CREATED
    assert remote.connections == [PLAN.server] and not remote.open
    assert remote.actions.count("admin_create") == 1
    prompt.assert_awaited_once_with(progress[-2])
    assert all(credentials.username not in event.model_dump_json() for event in progress)


@pytest.mark.parametrize("already_created", [False, True])
async def test_resume_only_rechecks_first_admin_without_reinstalling(already_created):
    remote = Server()
    remote.has_admin = False
    progress = []
    engine = SSHDeploymentEngine(remote)
    waiting = await engine.deploy(PLAN, confirm=AsyncMock(return_value=True), on_progress=progress.append)
    assert waiting.status == DeploymentStatus.AWAITING_ADMIN and not remote.open
    remote.has_admin = already_created
    prompt = AsyncMock(return_value=UserCreate(username="first_admin", password="Example password 119"))
    result = await engine.resume_bootstrap(waiting, request_admin=prompt, on_progress=progress.append)
    assert result.step == DeploymentStep.VERIFY and result.id == waiting.id
    assert result.admin == (AdminBootstrapStatus.EXISTING if already_created else AdminBootstrapStatus.CREATED)
    assert remote.actions.count("up") == remote.actions.count("sftp") == 1
    assert remote.actions.count("admin_check") == 2 and prompt.await_count == int(not already_created)
    assert remote.connections == [PLAN.server, PLAN.server] and not remote.open
