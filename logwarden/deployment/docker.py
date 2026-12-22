from logwarden.deployment.contracts import RemoteSession
from logwarden.deployment.diagnostics import ServerDiagnostics
from logwarden.deployment.docker_install import (
    ENGINE_PACKAGES,
    ConfirmDocker,
    DockerAction,
    DockerRequest,
    installation_command,
)
from logwarden.deployment.docker_runtime import (
    DOCKER_CLI,
    LOCAL_SOCKET,
    MINIMUM_CLIENT,
    MINIMUM_ENGINE,
    SUDO,
    DockerRuntime,
    docker_command,
    version_numbers,
)
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.state import (
    DeploymentState,
    DeploymentStatus,
    DeploymentStep,
    FailureCode,
    InvalidDeploymentTransition,
)


class DockerPreparation:
    def __init__(self, session: RemoteSession):
        self.session = session

    async def _test(self, *args: str) -> bool:
        result = await self.session.execute(args, timeout=10)
        if result.exit_code not in (0, 1):
            raise SSHError(FailureCode.COMMAND_FAILED)
        return result.exit_code == 0

    async def _approve(
        self, request: DockerRequest, diagnostics: ServerDiagnostics, confirm: ConfirmDocker | None,
    ) -> bool:
        if confirm is None:
            raise SSHError(FailureCode.DOCKER_CONFIRMATION_REQUIRED)
        if await confirm(request) is not True:
            return False
        if request.use_sudo:
            check = await self.session.execute((*SUDO, "/usr/bin/true"), timeout=10)
            if check.exit_code:
                raise SSHError(FailureCode.PERMISSION_DENIED)
        if request.packages:
            result = await self.session.execute(installation_command(request, diagnostics), timeout=600)
            if result.exit_code:
                raise SSHError(FailureCode.DOCKER_INSTALL_FAILED)
        return True

    async def _versions(self, use_sudo: bool) -> tuple[str, str, str | None]:
        docker = docker_command(use_sudo)
        result = await self.session.execute(
            (*docker, "version", "--format", "{{.Client.Version}} {{.Server.Version}}"), timeout=20,
        )
        if result.exit_code:
            raise SSHError(FailureCode.DOCKER_UNAVAILABLE)
        try:
            client, engine = result.stdout.split()
            if version_numbers(client) < MINIMUM_CLIENT or version_numbers(engine) < MINIMUM_ENGINE:
                raise SSHError(FailureCode.DOCKER_INCOMPATIBLE)
        except ValueError:
            raise SSHError(FailureCode.COMMAND_FAILED) from None
        compose = await self.session.execute((*docker, "compose", "version", "--short"), timeout=20)
        return client, engine, compose.stdout.strip() if compose.exit_code == 0 else None

    async def _compose_package(self, diagnostics: ServerDiagnostics) -> str:
        result = await self.session.execute(("dpkg-query", "-W", "-f=${Status}", "docker.io"), timeout=10)
        if result.exit_code not in (0, 1):
            raise SSHError(FailureCode.COMMAND_FAILED)
        if result.exit_code == 0 and result.stdout.endswith(" installed"):
            if diagnostics.distribution == "ubuntu":
                return "docker-compose-v2"
            if diagnostics.version == "13":
                return "docker-compose"
            raise SSHError(FailureCode.DOCKER_INCOMPATIBLE)
        return "docker-compose-plugin"

    async def run(self, state: DeploymentState, *, confirm: ConfirmDocker | None = None) -> DeploymentState:
        if state.status != DeploymentStatus.RUNNING or state.step != DeploymentStep.PREPARE_DOCKER or not state.diagnostics:
            raise InvalidDeploymentTransition("Docker preparation requires a confirmed deployment")
        diagnostics = state.diagnostics
        non_root = diagnostics.uid != 0
        use_sudo = False
        try:
            installed = await self._test("test", "-x", DOCKER_CLI)
            socket = await self._test("test", "-S", LOCAL_SOCKET)
            if state.plan.update_existing:
                if not installed or not socket:
                    return state.fail(FailureCode.DOCKER_UNAVAILABLE)
                use_sudo = diagnostics.installed.use_sudo
            elif not installed:
                if socket or await self._test("sh", "-c", "command -v docker || exit 1"):
                    return state.fail(FailureCode.DOCKER_UNAVAILABLE)
                request = DockerRequest(
                    state.plan, DockerAction.INSTALL_ENGINE, ENGINE_PACKAGES, non_root, configure_repository=True,
                )
                if not await self._approve(request, diagnostics, confirm):
                    return state.cancel()
                use_sudo = non_root
            elif not socket:
                return state.fail(FailureCode.DOCKER_UNAVAILABLE)
            elif non_root and not await self._test("test", "-w", LOCAL_SOCKET):
                request = DockerRequest(state.plan, DockerAction.USE_SUDO, (), True)
                if not await self._approve(request, diagnostics, confirm):
                    return state.cancel()
                use_sudo = True
            client, engine, compose = await self._versions(use_sudo)
            if compose is None and state.plan.update_existing:
                return state.fail(FailureCode.DOCKER_INCOMPATIBLE)
            if compose is None and installed:
                package = await self._compose_package(diagnostics)
                request = DockerRequest(state.plan, DockerAction.INSTALL_COMPOSE, (package,), non_root)
                if not await self._approve(request, diagnostics, confirm):
                    return state.cancel()
                client, engine, compose = await self._versions(use_sudo)
            if compose is None:
                return state.fail(FailureCode.DOCKER_INSTALL_FAILED)
        except SSHError as error:
            return state.fail(error.code)
        try:
            runtime = DockerRuntime(
                plan=state.plan, client_version=client, engine_version=engine, compose_version=compose, use_sudo=use_sudo,
            )
        except ValueError:
            return state.fail(FailureCode.DOCKER_INCOMPATIBLE)
        return state.complete_docker(runtime)
