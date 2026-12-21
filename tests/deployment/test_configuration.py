import asyncio
import base64
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from logwarden.deployment.configuration import ServerConfiguration, configuration_command
from logwarden.deployment.contracts import CommandResult
from logwarden.deployment.diagnostics import ServerDiagnostics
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


def configuring(**options):
    plan = DeploymentPlan(server=ServerTarget(host="node", username="operator"), version="v1", **options)
    report = ServerDiagnostics(
        plan=plan, distribution="debian", version="12", architecture="x86_64", memory_bytes=4 * 1024**3,
        memory_available_bytes=1024**3, disk_free_bytes=12 * 1024**3, uid=1000, install_dir=plan.install_dir,
        install_writable=True, log_source_root=plan.log_source_root,
        logs_readable=True if plan.log_source_root else None, busy_ports=(),
    )
    runtime = DockerRuntime(
        plan=plan, client_version="29.5.3", engine_version="29.5.3", compose_version="5.1.4", use_sudo=False,
    )
    state = DeploymentState(plan=plan).start().complete_step(DeploymentStep.CONNECT)
    return state.complete_diagnostics(report).confirm().complete_docker(runtime)


@pytest.mark.anyio
@pytest.mark.parametrize("status", list(ConfigurationStatus))
async def test_configuration_advances_without_receiving_credentials(status, monkeypatch):
    state = configuring()
    for name in ("JWT_SECRET_KEY", "PROVIDER_ENCRYPTION_KEY", "LOGWARDEN_POSTGRES_PASSWORD"):
        monkeypatch.setenv(name, "private-local-value")
    remote = AsyncMock()
    remote.execute.return_value = CommandResult(0, status.value + "\n", "private-remote-value")
    ready = await ServerConfiguration(remote).run(state)
    assert ready.step == DeploymentStep.UPLOAD and ready.status == DeploymentStatus.RUNNING
    assert ready.configuration == status and ready.id == state.id
    assert ready.docker == state.docker and ready.diagnostics == state.diagnostics
    assert ready.cancel().configuration == status
    assert DeploymentState.model_validate_json(ready.model_dump_json()) == ready
    remote.execute.assert_awaited_once_with(configuration_command(state.diagnostics), timeout=30)
    remote.upload.assert_not_awaited()
    assert "private" not in repr(remote.execute.await_args)
    assert "private" not in ready.model_dump_json()


def test_public_settings_use_plan_ports_and_resolved_linux_paths():
    state = configuring(
        install_dir="/srv/alias", log_source_root="/logs", api_port=8080, postgres_port=5432, redis_port=6379,
    )
    directory = "/srv/team's app"
    logs = "/var/log/team's data #1 $HOME $(echo bad)"
    report = state.diagnostics.model_copy(update={"install_dir": directory, "log_source_root": logs})
    shell, flags, option, script, label, root, source, settings = configuration_command(report)
    assert (shell, flags, option, label) == ("/bin/sh", "-eu", "-c", "logwarden")
    assert root == directory and source == logs
    assert logs not in script and directory not in script
    assert settings.splitlines() == [
        "LOGWARDEN_ENV_VERSION=1",
        "LOGWARDEN_API_PORT=8080",
        "LOGWARDEN_POSTGRES_PORT=5432",
        "LOGWARDEN_REDIS_PORT=6379",
        "LOG_SOURCE_ROOT='/var/log/team\\'s data #1 $HOME $(echo bad)'",
    ]
    assert configuration_command(configuring().diagnostics)[-2] == "/opt/logwarden/data/log-sources"


@pytest.mark.anyio
@pytest.mark.parametrize(("exit_code", "output", "failure"), [
    (20, "reused", FailureCode.CONFIGURATION_CONFLICT),
    (21, "created", FailureCode.PERMISSION_DENIED),
    (127, "", FailureCode.COMMAND_FAILED),
    (0, "created\nprivate", FailureCode.COMMAND_FAILED),
    (0, "", FailureCode.COMMAND_FAILED),
    (0, "unverified", FailureCode.COMMAND_FAILED),
])
async def test_configuration_failures_are_sanitized(exit_code, output, failure):
    remote = AsyncMock()
    remote.execute.return_value = CommandResult(exit_code, output, "private error")
    failed = await ServerConfiguration(remote).run(configuring())
    assert failed.failure == failure and failed.step == DeploymentStep.CONFIGURE
    assert failed.status == DeploymentStatus.FAILED and failed.configuration is None
    assert "private" not in failed.model_dump_json()


@pytest.mark.anyio
async def test_configuration_timeout_and_cancellation():
    remote = AsyncMock()
    remote.execute.side_effect = SSHError(FailureCode.TIMEOUT)
    service = ServerConfiguration(remote)
    assert (await service.run(configuring())).failure == FailureCode.TIMEOUT
    remote.execute.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await service.run(configuring())


@pytest.mark.anyio
async def test_only_active_configuration_can_run():
    remote = AsyncMock()
    state = configuring()
    ready = state.complete_configuration(ConfigurationStatus.CREATED)
    for invalid in (state.cancel(), ready, state.fail(FailureCode.COMMAND_FAILED)):
        with pytest.raises(InvalidDeploymentTransition):
            await ServerConfiguration(remote).run(invalid)
        with pytest.raises(InvalidDeploymentTransition):
            invalid.complete_configuration(ConfigurationStatus.REUSED)
    remote.execute.assert_not_awaited()
    with pytest.raises(ValidationError):
        DeploymentState.model_validate(ready.model_dump() | {"configuration": None})
    with pytest.raises(ValidationError):
        DeploymentState.model_validate(state.model_dump() | {"configuration": "created"})


def test_compose_uses_the_same_generated_password_for_postgres_and_clients():
    compose = (Path(__file__).resolve().parents[2] / "compose.yaml").read_text(encoding="utf-8")
    password = "${LOGWARDEN_POSTGRES_PASSWORD:-logwarden}"
    assert f"POSTGRES_PASSWORD: {password}" in compose
    assert f"DATABASE_URL: postgresql+psycopg://logwarden:{password}@postgres:5432/logwarden" in compose


@pytest.mark.skipif(sys.platform != "linux", reason="Requires native Linux filesystem permissions and coreutils")
def test_linux_environment_is_atomic_private_and_reusable(tmp_path):
    directory = tmp_path.resolve() / "team's $HOME"
    target = directory / ".env"

    def run(**options):
        state = configuring(install_dir=str(directory), **options)
        return subprocess.run(configuration_command(state.diagnostics), capture_output=True, timeout=10)

    created = run()
    assert created.returncode == 0 and created.stdout == b"created\n" and not created.stderr
    assert target.stat().st_mode & 0o777 == 0o600 and target.stat().st_uid == os.getuid()
    assert list(directory.iterdir()) == [target]
    original = target.read_bytes()
    values = dict(line.split("=", 1) for line in original.decode().splitlines())
    password = bytes.fromhex(values["LOGWARDEN_POSTGRES_PASSWORD"])
    jwt = bytes.fromhex(values["JWT_SECRET_KEY"])
    provider = base64.urlsafe_b64decode(values["PROVIDER_ENCRYPTION_KEY"])
    assert len({password, jwt, provider}) == 3
    assert all(len(value) == 32 for value in (password, jwt, provider))
    assert run().stdout == b"reused\n"
    assert run(api_port=9000).returncode == 20
    assert target.read_bytes() == original
    target.chmod(0o644)
    assert run().returncode == 20
    target.chmod(0o600)
    target.write_bytes(b"partial")
    assert run().returncode == 20 and target.read_bytes() == b"partial"
    target.rename(directory / "saved")
    target.symlink_to(directory / "saved")
    assert run().returncode == 20 and target.is_symlink()
