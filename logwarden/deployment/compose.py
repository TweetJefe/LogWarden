from pathlib import PurePosixPath

from logwarden.deployment.configuration import verify_configuration
from logwarden.deployment.contracts import RemoteSession
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.services import STATUS_FORMAT, StartedServices
from logwarden.deployment.updates import apply_update
from logwarden.deployment.state import (
    DeploymentState,
    DeploymentStatus,
    DeploymentStep,
    FailureCode,
    InvalidDeploymentTransition,
)

CHECK_RELEASE = r"""
export PATH=/usr/bin:/bin
root=$1
release=$2
uid=$(id -u)
[ "$(realpath -e -- "$release")" = "$release" ]
[ "$(stat -c '%u:%a' "$root/releases")" = "$uid:700" ]
[ "$(stat -c '%u:%a' "$release")" = "$uid:700" ]
[ "$(realpath -m -- "$root/data/git-sources")" = "$root/data/git-sources" ]
[ -f "$release/compose.yaml" ] && [ -f "$release/Dockerfile" ] || exit 1
[ ! -e "$release/.env" ]
unexpected=$(find "$release" \( ! -uid "$uid" -o -perm /022 -o ! \( -type f -o -type d \) \) -print -quit)
[ -z "$unexpected" ]
""".strip()


def compose_command(state: DeploymentState) -> tuple[str, ...]:
    if not state.diagnostics or not state.release or not state.docker:
        raise InvalidDeploymentTransition("Compose requires a verified release and Docker runtime")
    root = PurePosixPath(state.diagnostics.install_dir)
    directory = root / state.release.directory
    return (
        "/usr/bin/env", "-i", "PATH=/usr/bin:/bin", *state.docker.command,
        "compose", "--project-directory", str(directory), "--env-file", str(root / ".env"),
        "-f", str(directory / "compose.yaml"),
    )


async def verify_release(session: RemoteSession, state: DeploymentState) -> FailureCode | None:
    if not state.diagnostics or not state.release:
        raise InvalidDeploymentTransition("Missing release or server diagnostics")
    failure = await verify_configuration(session, state.diagnostics)
    if failure:
        return failure
    root = PurePosixPath(state.diagnostics.install_dir)
    checked = await session.execute((
        "/bin/sh", "-eu", "-c", CHECK_RELEASE, "logwarden", str(root), str(root / state.release.directory),
    ), timeout=30)
    return FailureCode.RELEASE_CONFLICT if checked.exit_code else None


class ServiceStartup:
    def __init__(self, session: RemoteSession):
        self.session = session

    async def run(self, state: DeploymentState) -> DeploymentState:
        if state.status != DeploymentStatus.RUNNING or state.step != DeploymentStep.START_SERVICES:
            raise InvalidDeploymentTransition("Service startup requires the active start step")
        command = compose_command(state)
        try:
            failure = await verify_release(self.session, state)
            if failure:
                return state.fail(failure)
            config = await self.session.execute((*command, "config", "--quiet"), timeout=30)
            if config.exit_code:
                return state.fail(FailureCode.COMPOSE_INVALID)
            if state.plan.update_existing:
                failure = await apply_update(self.session, state)
                if failure:
                    return state.fail(failure)
            else:
                started = await self.session.execute((
                    "/usr/bin/flock", "-n", "-E", "75", state.diagnostics.install_dir,
                    "/bin/sh", "-c", 'exec "$@" >/dev/null 2>&1', "logwarden",
                    *command, "up", "--detach", "--build", "--wait", "--wait-timeout", "180",
                ), timeout=1200)
                if started.exit_code == 75:
                    return state.fail(FailureCode.UPDATE_BUSY)
                if started.exit_code:
                    return state.fail(FailureCode.SERVICE_START_FAILED)
            status = await self.session.execute((*command, "ps", "--all", "--format", STATUS_FORMAT), timeout=30)
            if status.exit_code:
                return state.fail(FailureCode.NOT_READY)
        except SSHError as error:
            return state.fail(error.code)
        try:
            services = StartedServices.from_compose(status.stdout)
        except ValueError:
            return state.fail(FailureCode.NOT_READY)
        return state.complete_start(services)
