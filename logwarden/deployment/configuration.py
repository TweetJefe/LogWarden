from pathlib import PurePosixPath

from logwarden.deployment.contracts import RemoteSession
from logwarden.deployment.diagnostics import ServerDiagnostics
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.state import (
    ConfigurationStatus,
    DeploymentState,
    DeploymentStatus,
    DeploymentStep,
    FailureCode,
    InvalidDeploymentTransition,
)

PREPARE_ENVIRONMENT = r"""
export PATH=/usr/bin:/bin
export LC_ALL=C
umask 077
dir=$1
logs=$2
settings=$3
uid=$(id -u)
[ "$(realpath -m -- "$dir")" = "$dir" ] || exit 20
[ "$(realpath -m -- "$logs")" = "$logs" ] || exit 20
if [ "${4:-prepare}" != prepare ]; then
    [ -d "$dir" ] || exit 20
else
    mkdir -p -- "$dir" || exit 21
fi
cd -- "$dir" || exit 21
[ "$(pwd -P)" = "$dir" ] || exit 20
[ "$(stat -c %u .)" = "$uid" ] || exit 21
writable=$(find . -maxdepth 0 -perm /022 -print) || exit 21
[ -z "$writable" ] || exit 21

random_hex() {
    od -An -v -N "$1" -tx1 /dev/urandom | tr -d ' \n'
}

validate() {
    [ ! -L "$1" ] && [ -f "$1" ] || return 1
    [ "$(stat -c '%u:%a:%h' "$1")" = "$uid:600:1" ] || return 1
    [ "$(stat -c %s "$1")" -le 16384 ] || return 1
    sed -n '1p' "$1" | grep -Exq 'COMPOSE_PROJECT_NAME=logwarden-[a-f0-9]{16}' || return 1
    sed -n '2p' "$1" | grep -Exq 'LOGWARDEN_POSTGRES_PASSWORD=[a-f0-9]{64}' || return 1
    sed -n '3p' "$1" | grep -Exq 'JWT_SECRET_KEY=[a-f0-9]{64}' || return 1
    sed -n '4p' "$1" | grep -Exq 'PROVIDER_ENCRYPTION_KEY=[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]=' || return 1
    { head -n 4 "$1"; printf '%s\n' "$settings"; } | cmp -s - "$1"
}

if [ -e .env ] || [ -L .env ]; then
    validate .env || exit 20
    if [ "${4:-prepare}" = identify ]; then
        sed -n '1s/^COMPOSE_PROJECT_NAME=//p' .env
        sha256sum .env | cut -d ' ' -f 1
        exit 0
    fi
    echo reused
    exit 0
fi
[ "${4:-prepare}" = prepare ] || exit 20
[ ! -e compose.yaml ] && [ ! -L compose.yaml ] || exit 20
[ ! -e releases ] && [ ! -L releases ] || exit 20
tmp=$(mktemp .logwarden-env.XXXXXXXX)
trap 'rm -f -- "$tmp"' EXIT
{
    printf 'COMPOSE_PROJECT_NAME=logwarden-%s\n' "$(random_hex 8)"
    printf 'LOGWARDEN_POSTGRES_PASSWORD=%s\n' "$(random_hex 32)"
    printf 'JWT_SECRET_KEY=%s\n' "$(random_hex 32)"
    printf 'PROVIDER_ENCRYPTION_KEY=%s\n' "$(head -c 32 /dev/urandom | base64 | tr -- '+/' '-_')"
    printf '%s\n' "$settings"
} > "$tmp"
validate "$tmp" || exit 1
ln -T -- "$tmp" .env || exit 20
echo created
""".strip()


def configuration_command(
    report: ServerDiagnostics, *, verify_only: bool = False, identify: bool = False,
) -> tuple[str, ...]:
    plan = report.plan
    logs = report.log_source_root or str(PurePosixPath(report.install_dir) / "data" / "log-sources")
    quoted_logs = logs.replace("'", "\\'")
    settings = "\n".join((
        "LOGWARDEN_ENV_VERSION=1",
        f"LOGWARDEN_API_PORT={plan.api_port}",
        f"LOGWARDEN_POSTGRES_PORT={plan.postgres_port}",
        f"LOGWARDEN_REDIS_PORT={plan.redis_port}",
        f"LOG_SOURCE_ROOT='{quoted_logs}'",
    ))
    args = ("/bin/sh", "-eu", "-c", PREPARE_ENVIRONMENT, "logwarden", report.install_dir, logs, settings)
    if identify:
        return (*args, "identify")
    return (*args, "verify") if verify_only or plan.update_existing else args


async def verify_configuration(session: RemoteSession, report: ServerDiagnostics) -> FailureCode | None:
    result = await session.execute(configuration_command(report, verify_only=True), timeout=30)
    if result.exit_code == 20:
        return FailureCode.CONFIGURATION_CONFLICT
    if result.exit_code == 21:
        return FailureCode.PERMISSION_DENIED
    if result.exit_code or result.stdout.removesuffix("\n") != "reused":
        return FailureCode.COMMAND_FAILED
    return None


class ServerConfiguration:
    def __init__(self, session: RemoteSession):
        self.session = session

    async def run(self, state: DeploymentState) -> DeploymentState:
        if state.status != DeploymentStatus.RUNNING or state.step != DeploymentStep.CONFIGURE or not state.diagnostics:
            raise InvalidDeploymentTransition("Configuration requires the active configuration step")
        try:
            result = await self.session.execute(configuration_command(state.diagnostics), timeout=30)
        except SSHError as error:
            return state.fail(error.code)
        if result.exit_code == 20:
            return state.fail(FailureCode.CONFIGURATION_CONFLICT)
        if result.exit_code == 21:
            return state.fail(FailureCode.PERMISSION_DENIED)
        if result.exit_code:
            return state.fail(FailureCode.COMMAND_FAILED)
        try:
            status = ConfigurationStatus(result.stdout.removesuffix("\n"))
        except ValueError:
            return state.fail(FailureCode.COMMAND_FAILED)
        return state.complete_configuration(status)
