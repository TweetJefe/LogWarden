import json
import re
from pathlib import PurePosixPath

from logwarden.deployment.configuration import configuration_command
from logwarden.deployment.contracts import RemoteSession
from logwarden.deployment.diagnostics import InstalledRelease, ServerDiagnostics
from logwarden.deployment.docker_install import ConfirmDocker, DockerAction, DockerRequest
from logwarden.deployment.docker_runtime import LOCAL_SOCKET, docker_command
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.state import DeploymentState, FailureCode

INSPECT_FORMAT = "\t".join((
    "{{.Id}}", '{{index .Config.Labels "com.docker.compose.project"}}',
    '{{index .Config.Labels "com.docker.compose.service"}}',
    '{{index .Config.Labels "com.docker.compose.project.working_dir"}}',
    "{{json .NetworkSettings.Ports}}",
    '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql"}}{{.Name}}{{end}}{{end}}',
))

UPDATE = r"""
root=$1
project=$2
directory=$3
expected=$4
environment=$5
shift 5
cd -- "$root"
[ "$(pwd -P)" = "$root" ] || exit 20
[ ! -L .env ] && [ "$(head -n 1 .env)" = "COMPOSE_PROJECT_NAME=$project" ] || exit 20
check_env() {
    [ ! -L .env ] && [ -f .env ] && [ "$(sha256sum .env | cut -d ' ' -f 1)" = "$environment" ] || exit 21
}
check_env
ids=$("$@" container inspect --format '{{.Id}}' "$project-api-1" "$project-postgres-1" "$project-redis-1") || exit 20
[ "$ids" = "$expected" ] || exit 20
set -- "$@" compose --project-name "$project" --project-directory "$directory" --env-file "$root/.env" -f "$directory/compose.yaml"
"$@" build migrations api worker beat >/dev/null 2>&1 || exit 22
check_env
"$@" stop --timeout 60 beat worker api >/dev/null 2>&1 || exit 23
"$@" up --no-deps --force-recreate --exit-code-from migrations migrations >/dev/null 2>&1 || exit 24
"$@" up --no-deps --force-recreate --detach --wait --wait-timeout 180 api worker beat >/dev/null 2>&1 || exit 23
""".strip()


def version_parts(version: str) -> tuple[int, ...]:
    if not re.fullmatch(r"v?(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}", version):
        raise SSHError(FailureCode.VERSION_UNSUPPORTED)
    return tuple(map(int, version.removeprefix("v").split(".")))


def parse_installation(
    report: ServerDiagnostics, project: str, output: str, use_sudo: bool, environment_digest: str,
) -> InstalledRelease:
    services = ("api", "postgres", "redis")
    ids = {}
    try:
        for line, service, internal, port in zip(
            output.splitlines(), services, (8000, 5432, 6379), report.plan.service_ports, strict=True,
        ):
            identifier, owner, name, directory, ports, volume = line.split("\t")
            if owner != project or name != service:
                raise ValueError
            bindings = json.loads(ports)
            if not isinstance(bindings, dict) or bindings.get(f"{internal}/tcp") != [
                {"HostIp": "127.0.0.1", "HostPort": str(port)},
            ]:
                raise ValueError
            if service == "postgres" and volume != f"{project}_postgres_data":
                raise ValueError
            if service == "api":
                root = PurePosixPath(report.install_dir) / "releases"
                path = PurePosixPath(directory)
                if path.parent != root or str(path) != directory:
                    raise ValueError
                version, _, digest = path.name.rpartition("-")
                version_parts(version)
            ids[service] = identifier
        return InstalledRelease(
            project=project, version=version, digest=digest, environment_digest=environment_digest, api_id=ids["api"],
            postgres_id=ids["postgres"], redis_id=ids["redis"], use_sudo=use_sudo,
        )
    except (ValueError, RecursionError):
        raise SSHError(FailureCode.INSTALLATION_MISMATCH) from None


async def inspect_installation(
    session: RemoteSession, report: ServerDiagnostics, use_sudo: bool, *, allow_stopped_api: bool = False,
) -> InstalledRelease:
    identity = await session.execute(configuration_command(report, identify=True), timeout=30)
    project, _, environment_digest = identity.stdout.removesuffix("\n").partition("\n")
    if identity.exit_code == 21:
        raise SSHError(FailureCode.PERMISSION_DENIED)
    if (
        identity.exit_code or not re.fullmatch(r"logwarden-[a-f0-9]{16}", project)
        or not re.fullmatch(r"[a-f0-9]{64}", environment_digest)
    ):
        raise SSHError(FailureCode.CONFIGURATION_CONFLICT)
    template = INSPECT_FORMAT
    if allow_stopped_api:
        template = template.replace(
            "{{json .NetworkSettings.Ports}}",
            '{{if and (eq (index .Config.Labels "com.docker.compose.service") "api") (eq .State.Status "exited")}}'
            '{{json .HostConfig.PortBindings}}{{else}}{{json .NetworkSettings.Ports}}{{end}}',
        )
    result = await session.execute((
        "/usr/bin/env", "-i", "PATH=/usr/bin:/bin", *docker_command(use_sudo),
        "container", "inspect", "--format", template,
        f"{project}-api-1", f"{project}-postgres-1", f"{project}-redis-1",
    ), timeout=20)
    if result.exit_code:
        raise SSHError(FailureCode.INSTALLATION_MISMATCH)
    return parse_installation(report, project, result.stdout, use_sudo, environment_digest)


async def existing_installation(
    session: RemoteSession, report: ServerDiagnostics, confirm: ConfirmDocker | None, *, allow_stopped_api: bool = False,
) -> InstalledRelease | None:
    socket = await session.execute(("test", "-S", LOCAL_SOCKET), timeout=10)
    if socket.exit_code:
        raise SSHError(FailureCode.DOCKER_UNAVAILABLE)
    use_sudo = report.uid != 0 and (await session.execute(("test", "-w", LOCAL_SOCKET), timeout=10)).exit_code != 0
    if use_sudo:
        if confirm is None:
            raise SSHError(FailureCode.DOCKER_CONFIRMATION_REQUIRED)
        if await confirm(DockerRequest(report.plan, DockerAction.USE_SUDO, (), True)) is not True:
            return None
    return await inspect_installation(session, report, use_sudo, allow_stopped_api=allow_stopped_api)


async def check_update(
    session: RemoteSession, report: ServerDiagnostics, confirm: ConfirmDocker | None,
) -> InstalledRelease | None:
    target = version_parts(report.plan.version)
    current = await existing_installation(session, report, confirm)
    if current is None:
        return None
    installed = version_parts(current.version)
    if target < installed:
        raise SSHError(FailureCode.DOWNGRADE_BLOCKED)
    return current


async def apply_update(session: RemoteSession, state: DeploymentState) -> FailureCode | None:
    report = state.diagnostics
    current = report.installed
    if await inspect_installation(session, report, state.docker.use_sudo) != current:
        return FailureCode.INSTALLATION_MISMATCH
    directory = PurePosixPath(report.install_dir) / state.release.directory
    ids = "\n".join((current.api_id, current.postgres_id, current.redis_id))
    result = await session.execute((
        "/usr/bin/env", "-i", "PATH=/usr/bin:/bin", "/usr/bin/flock", "-n", "-E", "75", report.install_dir,
        "/bin/sh", "-eu", "-c", UPDATE, "logwarden", report.install_dir, current.project,
        str(directory), ids, current.environment_digest, *state.docker.command,
    ), timeout=1200)
    if result.exit_code:
        return {
            20: FailureCode.INSTALLATION_MISMATCH,
            21: FailureCode.CONFIGURATION_CONFLICT,
            22: FailureCode.UPDATE_BUILD_FAILED,
            24: FailureCode.UPDATE_MIGRATION_FAILED,
            75: FailureCode.UPDATE_BUSY,
        }.get(result.exit_code, FailureCode.SERVICE_START_FAILED)
    active = await inspect_installation(session, report, state.docker.use_sudo)
    if (
        active.project != current.project or active.environment_digest != current.environment_digest
        or active.version != state.release.version
        or active.digest != state.release.sha256 or active.api_id == current.api_id
        or active.postgres_id != current.postgres_id or active.redis_id != current.redis_id
    ):
        return FailureCode.INSTALLATION_MISMATCH
    return None
