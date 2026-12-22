import asyncio
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from logwarden.deployment.bundle import Release
from logwarden.deployment.compose import CHECK_RELEASE, ServiceStartup, compose_command
from logwarden.deployment.configuration import configuration_command
from logwarden.deployment.contracts import CommandResult
from logwarden.deployment.docker_runtime import SUDO
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.services import STATUS_FORMAT, StartedServices
from logwarden.deployment.state import (
    ConfigurationStatus,
    DeploymentState,
    DeploymentStep,
    FailureCode,
    InvalidDeploymentTransition,
)
from tests.deployment.support import configuring

pytestmark = pytest.mark.anyio
OK = CommandResult(0, "", "")
READY = "api|running|healthy|0\nbeat|running|healthy|0\nmigrations|exited||0\n" \
        "postgres|running|healthy|0\nredis|running|healthy|0\nworker|running|healthy|0\n"


def starting(*, sudo=False):
    state = configuring(install_dir="/srv/team's $logs").complete_configuration(ConfigurationStatus.REUSED)
    state = state.model_copy(update={"docker": state.docker.model_copy(update={"use_sudo": sudo})})
    release = Release(version=state.plan.version, sha256="1" * 64, file_count=220, size_bytes=123)
    return state.complete_upload(release)


def responses():
    return [CommandResult(0, "reused\n", ""), OK, OK, OK, CommandResult(0, READY, "")]


@pytest.mark.parametrize("sudo", [False, True])
async def test_checked_release_and_clean_environment_used_for_all_compose_commands(sudo):
    session = AsyncMock()
    session.execute.side_effect = responses()
    state = starting(sudo=sudo)
    ready = await ServiceStartup(session).run(state)
    assert ready.step == DeploymentStep.BOOTSTRAP
    assert ready.services.healthy == ("api", "beat", "postgres", "redis", "worker")
    assert ready.services.migration_exit_code == 0
    assert ready.release == state.release and ready.id == state.id
    assert ready.cancel().services == ready.services
    assert DeploymentState.model_validate_json(ready.model_dump_json()) == ready
    root = state.diagnostics.install_dir
    directory = f"{root}/{state.release.directory}"
    command = compose_command(state)
    assert command == (
        "/usr/bin/env", "-i", "PATH=/usr/bin:/bin", *state.docker.command,
        "compose", "--project-directory", directory, "--env-file", f"{root}/.env",
        "-f", f"{directory}/compose.yaml",
    )
    assert (SUDO[0] in command) == sudo
    env, release, config, up, ps = session.execute.await_args_list
    assert env.args[0] == configuration_command(state.diagnostics, verify_only=True)
    assert release.args[0] == ("/bin/sh", "-eu", "-c", CHECK_RELEASE, "logwarden", root, directory)
    assert config.args[0] == (*command, "config", "--quiet")
    assert up.args[0][:5] == ("/usr/bin/flock", "-n", "-E", "75", root)
    assert up.args[0][9:] == (*command, "up", "--detach", "--build", "--wait", "--wait-timeout", "180")
    assert up.kwargs["timeout"] > 180
    assert ps.args[0] == (*command, "ps", "--all", "--format", STATUS_FORMAT)


@pytest.mark.parametrize(("index", "code", "failure"), [
    (0, 20, FailureCode.CONFIGURATION_CONFLICT),
    (0, 21, FailureCode.PERMISSION_DENIED),
    (1, 1, FailureCode.RELEASE_CONFLICT),
    (2, 1, FailureCode.COMPOSE_INVALID),
    (3, 1, FailureCode.SERVICE_START_FAILED),
    (3, 75, FailureCode.UPDATE_BUSY),
    (4, 1, FailureCode.NOT_READY),
])
async def test_first_error_stops_commands_and_discards_output(index, code, failure):
    session = AsyncMock()
    session.execute.side_effect = responses()[:index] + [CommandResult(code, "private-output", "private-error")]
    failed = await ServiceStartup(session).run(starting())
    assert failed.failure == failure and failed.step == DeploymentStep.START_SERVICES
    assert failed.services is None and "private" not in failed.model_dump_json()
    assert session.execute.await_count == index + 1


@pytest.mark.parametrize("status", [
    "", "private", READY.replace("migrations|exited||0", "migrations|exited||1"),
    READY.replace("migrations|exited||0", "migrations|running||0"),
    READY.replace("migrations|exited||0\n", ""), READY.replace("worker|running|healthy", "worker|running|starting"),
    READY.replace("beat|running|healthy|0\n", ""), READY.replace("running", "restarting"),
    READY + "api|running|healthy|0\n", READY + "migrations|exited||0\n", READY + "unknown|running|healthy|0\n",
])
async def test_bad_status_does_not_pass_bootstrap_gate(status):
    session = AsyncMock()
    session.execute.side_effect = responses()[:-1] + [CommandResult(0, status, "")]
    failed = await ServiceStartup(session).run(starting())
    assert failed.failure == FailureCode.NOT_READY
    assert failed.services is None and "private" not in failed.model_dump_json()


async def test_timeout_and_cancellation_during_build():
    session = AsyncMock()
    session.execute.side_effect = responses()[:3] + [SSHError(FailureCode.TIMEOUT)]
    assert (await ServiceStartup(session).run(starting())).failure == FailureCode.TIMEOUT
    session.execute.side_effect = responses()[:3] + [asyncio.CancelledError]
    with pytest.raises(asyncio.CancelledError):
        await ServiceStartup(session).run(starting())


async def test_bootstrap_requires_complete_evidence():
    session = AsyncMock()
    state = starting()
    with pytest.raises(InvalidDeploymentTransition):
        await ServiceStartup(session).run(state.cancel())
    session.execute.assert_not_awaited()
    with pytest.raises(InvalidDeploymentTransition):
        state.complete_step(DeploymentStep.START_SERVICES)
    with pytest.raises(ValidationError):
        DeploymentState.model_validate(state.model_dump() | {"step": "bootstrap"})
    with pytest.raises(ValidationError):
        StartedServices(healthy=("api",), migration_exit_code=0)
    with pytest.raises(ValidationError):
        DeploymentState.model_validate(state.model_dump() | {"services": StartedServices.from_compose(READY)})
