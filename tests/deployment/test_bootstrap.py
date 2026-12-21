import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from pydantic import SecretStr, ValidationError

from logwarden.deployment.bootstrap import AdminBootstrap
from logwarden.deployment.bundle import Release
from logwarden.deployment.compose import compose_command
from logwarden.deployment.contracts import CommandResult
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.services import StartedServices
from logwarden.deployment.state import (
    ConfigurationStatus,
    DeploymentState,
    DeploymentStatus,
    DeploymentStep,
    FailureCode,
    InvalidDeploymentTransition,
)
from logwarden.users.enums import AdminBootstrapStatus
from logwarden.users.schemas import UserCreate
from tests.deployment.support import configuring

pytestmark = pytest.mark.anyio
CREDENTIALS = UserCreate(username="admin_test", password="Special $'\\\n\u0416 password!")
VERIFIED = [CommandResult(0, "reused\n", ""), CommandResult(0, "", "")]
REQUIRED = CommandResult(0, "required\n", "")


@pytest.fixture
def state():
    ready = configuring().complete_configuration(ConfigurationStatus.CREATED)
    uploaded = ready.complete_upload(Release(version=ready.plan.version, sha256="d" * 64, file_count=220, size_bytes=123))
    return uploaded.complete_start(StartedServices(
        healthy=("api", "worker", "beat", "redis", "postgres"), migration_exit_code=0,
    ))


@pytest.mark.parametrize("outcome", ["created", "existing"])
async def test_admin_creation_revalidates_release_and_only_sends_secret_over_stdin(state, outcome):
    session = AsyncMock()
    session.execute.side_effect = [*VERIFIED, REQUIRED, *VERIFIED, CommandResult(0, outcome + "\n", "")]
    prompt = AsyncMock(return_value=CREDENTIALS)
    result = await AdminBootstrap(session).run(state, request_admin=prompt)
    assert result.admin == outcome and result.step == DeploymentStep.VERIFY and result.id == state.id
    prompt.assert_awaited_once_with(state)
    command = (*compose_command(state), "exec", "-T", "api", "python", "-m", "logwarden.cli", "bootstrap-admin")
    calls = session.execute.await_args_list
    assert calls[2].args[0] == (*command, "--check") and "stdin" not in calls[2].kwargs
    assert calls[:2] == calls[3:5] and calls[5].args[0] == command
    payload = calls[5].kwargs["stdin"]
    assert isinstance(payload, SecretStr)
    assert UserCreate.model_validate(json.loads(payload.get_secret_value())) == CREDENTIALS
    assert "Special" not in repr(calls) and "Special" not in result.model_dump_json()
    assert CREDENTIALS.username not in result.model_dump_json() and CREDENTIALS.username not in repr(calls)
    session.upload.assert_not_awaited()


@pytest.mark.parametrize(("exit_code", "output", "failure"), [
    (0, "existing", None),
    (0, "blocked", FailureCode.ADMIN_RECOVERY_REQUIRED),
    (0, "created", FailureCode.ADMIN_BOOTSTRAP_FAILED),
    (0, "private-output", FailureCode.ADMIN_BOOTSTRAP_FAILED),
    (1, "existing", FailureCode.ADMIN_BOOTSTRAP_FAILED),
])
async def test_password_is_not_requested_without_confirmed_empty_database(state, exit_code, output, failure):
    session = AsyncMock()
    session.execute.side_effect = [*VERIFIED, CommandResult(exit_code, output, "private-error")]
    prompt = AsyncMock()
    result = await AdminBootstrap(session).run(state, request_admin=prompt)
    prompt.assert_not_awaited()
    assert result.failure == failure and "private" not in result.model_dump_json()
    assert result.admin == (None if failure else AdminBootstrapStatus.EXISTING)


@pytest.mark.parametrize(("response", "failure"), [
    (CommandResult(0, "required", ""), FailureCode.ADMIN_BOOTSTRAP_FAILED),
    (CommandResult(0, "blocked", ""), FailureCode.ADMIN_RECOVERY_REQUIRED),
    (CommandResult(1, "", "private-error"), FailureCode.ADMIN_BOOTSTRAP_FAILED),
    (SSHError(FailureCode.TIMEOUT), FailureCode.TIMEOUT),
])
async def test_creation_failures_are_not_retried(state, response, failure):
    session = AsyncMock()
    session.execute.side_effect = [*VERIFIED, REQUIRED, *VERIFIED, response]
    result = await AdminBootstrap(session).run(state, request_admin=AsyncMock(return_value=CREDENTIALS))
    assert result.failure == failure and result.step == DeploymentStep.BOOTSTRAP
    assert result.admin is None and session.execute.await_count == 6


async def test_config_changed_while_waiting_does_not_send_password(state):
    session = AsyncMock()
    session.execute.side_effect = [*VERIFIED, REQUIRED, CommandResult(20, "", "")]
    result = await AdminBootstrap(session).run(state, request_admin=AsyncMock(return_value=CREDENTIALS))
    assert result.failure == FailureCode.CONFIGURATION_CONFLICT
    assert not any("stdin" in call.kwargs for call in session.execute.await_args_list)


async def test_cancel_invalid_input_and_interruption(state):
    for answer, status in [(None, DeploymentStatus.CANCELLED), ("invalid", DeploymentStatus.FAILED)]:
        session = AsyncMock()
        session.execute.side_effect = [*VERIFIED, REQUIRED]
        result = await AdminBootstrap(session).run(state, request_admin=AsyncMock(return_value=answer))
        assert result.status == status and result.admin is None and session.execute.await_count == 3
    session.execute.side_effect = [*VERIFIED, REQUIRED]
    with pytest.raises(asyncio.CancelledError):
        await AdminBootstrap(session).run(state, request_admin=AsyncMock(side_effect=asyncio.CancelledError))


async def test_state_cannot_skip_bootstrap_or_inject_credentials(state):
    waiting = state.await_admin()
    assert DeploymentState.model_validate_json(waiting.model_dump_json()).resume_bootstrap() == state
    assert waiting.cancel().status == DeploymentStatus.CANCELLED
    with pytest.raises(InvalidDeploymentTransition):
        await AdminBootstrap(AsyncMock()).run(waiting)
    with pytest.raises(InvalidDeploymentTransition):
        state.complete_bootstrap(AdminBootstrapStatus.REQUIRED)
    for change in ({"step": "verify"}, {"admin": "existing"}, {"password": "private"}, {"step": "verify", "admin": "blocked"}):
        with pytest.raises(ValidationError):
            DeploymentState.model_validate(state.model_dump() | change)
