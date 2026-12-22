import asyncio
from pathlib import Path

from logwarden.deployment.bootstrap import AdminBootstrap
from logwarden.deployment.bundle import SOURCE_ROOT, BundleError
from logwarden.deployment.compose import ServiceStartup
from logwarden.deployment.configuration import ServerConfiguration
from logwarden.deployment.contracts import ConfirmDeployment, ProgressHandler, RemoteConnector, RequestAdmin
from logwarden.deployment.diagnostics import ResourceTargets
from logwarden.deployment.docker import DockerPreparation
from logwarden.deployment.docker_install import ConfirmDocker
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.schemas import DeploymentPlan
from logwarden.deployment.server_checks import ServerChecks
from logwarden.deployment.state import DeploymentState, DeploymentStatus, DeploymentStep, FailureCode
from logwarden.deployment.tunnel import verify_deployment
from logwarden.deployment.upload import ReleaseUpload


class SSHDeploymentEngine:
    def __init__(
        self, connector: RemoteConnector, *, source_root: Path = SOURCE_ROOT, targets: ResourceTargets = ResourceTargets(),
    ):
        self.connector = connector
        self.source_root = source_root
        self.targets = targets

    async def deploy(
        self, plan: DeploymentPlan, *, confirm: ConfirmDeployment, on_progress: ProgressHandler,
        confirm_docker: ConfirmDocker | None = None, request_admin: RequestAdmin | None = None,
    ) -> DeploymentState:
        state = DeploymentState(plan=plan).start()

        def advance(next_state: DeploymentState) -> None:
            nonlocal state
            state = next_state
            on_progress(state)

        on_progress(state)
        try:
            async with self.connector.connect(plan.server) as session:
                advance(state.complete_step(DeploymentStep.CONNECT))
                advance(await ServerChecks(session).run(state, targets=self.targets, confirm_docker=confirm_docker))
                if state.status != DeploymentStatus.AWAITING_CONFIRMATION:
                    return state
                if await confirm(state) is not True:
                    advance(state.cancel())
                    return state
                advance(state.confirm())
                upload = ReleaseUpload(session, source_root=self.source_root)
                await upload.prepare(plan.version)
                advance(await DockerPreparation(session).run(state, confirm=confirm_docker))
                for stage in (ServerConfiguration(session), upload, ServiceStartup(session)):
                    if state.status != DeploymentStatus.RUNNING:
                        break
                    advance(await stage.run(state))
                if state.status == DeploymentStatus.RUNNING:
                    advance(await AdminBootstrap(session).run(state, request_admin=request_admin))
                if state.status == DeploymentStatus.RUNNING:
                    advance(await verify_deployment(session, state))
        except BundleError:
            advance(state.fail(FailureCode.BUNDLE_INVALID))
        except SSHError as error:
            if state.status == DeploymentStatus.RUNNING:
                advance(state.fail(error.code))
            elif state.status == DeploymentStatus.AWAITING_CONFIRMATION:
                raise
        except asyncio.CancelledError:
            if state.status in (DeploymentStatus.RUNNING, DeploymentStatus.AWAITING_CONFIRMATION):
                advance(state.cancel())
            raise
        return state

    async def resume_bootstrap(
        self, state: DeploymentState, *, request_admin: RequestAdmin, on_progress: ProgressHandler,
    ) -> DeploymentState:
        active = state.resume_bootstrap()
        on_progress(active)
        try:
            async with self.connector.connect(active.plan.server) as session:
                result = await AdminBootstrap(session).run(active, request_admin=request_admin)
                if result.status == DeploymentStatus.RUNNING:
                    active = result
                    on_progress(active)
                    result = await verify_deployment(session, active)
        except SSHError as error:
            result = active.fail(error.code)
        except asyncio.CancelledError:
            on_progress(active.cancel())
            raise
        on_progress(result)
        return result
