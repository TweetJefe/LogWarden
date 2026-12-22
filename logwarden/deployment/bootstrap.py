import json

from pydantic import SecretStr, ValidationError

from logwarden.deployment.compose import compose_command, verify_release
from logwarden.deployment.contracts import RemoteSession, RequestAdmin
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.state import (
    DeploymentState,
    DeploymentStatus,
    DeploymentStep,
    FailureCode,
    InvalidDeploymentTransition,
)
from logwarden.users.enums import AdminBootstrapStatus
from logwarden.users.schemas import UserCreate


class AdminBootstrap:
    def __init__(self, session: RemoteSession):
        self.session = session

    async def _invoke(self, state: DeploymentState, data: UserCreate | None = None) -> AdminBootstrapStatus:
        failure = await verify_release(self.session, state)
        if failure:
            raise SSHError(failure)
        command = (*compose_command(state), "exec", "-T", "api", "python", "-m", "logwarden.cli", "bootstrap-admin")
        if data is None:
            result = await self.session.execute((*command, "--check"), timeout=30)
        else:
            payload = SecretStr(json.dumps({
                "username": data.username,
                "password": data.password.get_secret_value(),
            }))
            result = await self.session.execute(command, timeout=60, stdin=payload)
        if result.exit_code:
            raise SSHError(FailureCode.ADMIN_BOOTSTRAP_FAILED)
        try:
            return AdminBootstrapStatus(result.stdout.removesuffix("\n"))
        except ValueError:
            raise SSHError(FailureCode.ADMIN_BOOTSTRAP_FAILED) from None

    async def run(self, state: DeploymentState, *, request_admin: RequestAdmin | None = None) -> DeploymentState:
        if state.status != DeploymentStatus.RUNNING or state.step != DeploymentStep.BOOTSTRAP:
            raise InvalidDeploymentTransition("Administrator setup requires the active bootstrap step")
        try:
            status = await self._invoke(state)
            if status == AdminBootstrapStatus.CREATED:
                return state.fail(FailureCode.ADMIN_BOOTSTRAP_FAILED)
            if status == AdminBootstrapStatus.REQUIRED:
                if state.plan.update_existing:
                    return state.fail(FailureCode.ADMIN_RECOVERY_REQUIRED)
                if request_admin is None:
                    return state.await_admin()
                try:
                    data = await request_admin(state)
                except ValidationError:
                    return state.fail(FailureCode.INVALID_ADMIN_INPUT)
                if data is None:
                    return state.cancel()
                if not isinstance(data, UserCreate):
                    return state.fail(FailureCode.INVALID_ADMIN_INPUT)
                status = await self._invoke(state, data)
        except SSHError as error:
            return state.fail(error.code)
        if status == AdminBootstrapStatus.BLOCKED:
            return state.fail(FailureCode.ADMIN_RECOVERY_REQUIRED)
        if status == AdminBootstrapStatus.REQUIRED:
            return state.fail(FailureCode.ADMIN_BOOTSTRAP_FAILED)
        return state.complete_bootstrap(status)
