from pydantic import ValidationError

from logwarden.deployment.contracts import RemoteSession
from logwarden.deployment.diagnostics import ResourceTargets, ServerDiagnostics, resolved_directory
from logwarden.deployment.docker_install import ConfirmDocker
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.updates import check_update
from logwarden.deployment.schemas import DeploymentPlan
from logwarden.deployment.state import (
    DeploymentState,
    DeploymentStatus,
    DeploymentStep,
    FailureCode,
    InvalidDeploymentTransition,
)

INSTALL_CHECK = """
path=$1
while [ ! -e "$path" ] && [ ! -L "$path" ]; do
    path=${path%/*}
    path=${path:-/}
    [ "$path" != / ] || break
done
if [ -d "$path" ] && [ -w "$path" ] && [ -x "$path" ]; then
    echo writable
else
    echo denied
fi
df -B1 --output=avail -- "$path"
""".strip()

PORT_CHECK = """
BEGIN {
    ports[sprintf("%04X", api)] = api
    ports[sprintf("%04X", postgres)] = postgres
    ports[sprintf("%04X", redis)] = redis
}
FNR == 1 {
    if ($2 != "local_address" || $4 != "st") exit 1
    headers++
    next
}
$4 == "0A" {
    split($2, local, ":")
    if (local[2] in ports && local[1] ~ /^(00000000|0100007F|00000000000000000000000000000000|0000000000000000FFFF00000100007F)$/)
        print ports[local[2]]
}
END {
    if (headers != ARGC - 1) exit 1
    print "checked"
}
""".strip()


class InvalidProbeResult(Exception):
    pass


def _number(value: str) -> int:
    if not value.isascii() or not value.isdecimal() or len(value) > 20:
        raise InvalidProbeResult
    return int(value)


def _release(text: str) -> tuple[str, str]:
    fields = {}
    for line in text.splitlines():
        name, _, value = line.partition("=")
        if name in {"ID", "VERSION_ID"}:
            if name in fields:
                raise InvalidProbeResult
            value = value.strip()
            if len(value) >= 2 and value[0] in ("'", '"') and value[-1] == value[0]:
                value = value[1:-1]
            fields[name] = value
    if not fields.get("ID") or not fields.get("VERSION_ID"):
        raise InvalidProbeResult
    return fields["ID"], fields["VERSION_ID"]


class ServerChecks:
    def __init__(self, session: RemoteSession):
        self.session = session

    async def _read(self, *args: str) -> str:
        result = await self.session.execute(args, timeout=10)
        if result.exit_code != 0:
            raise InvalidProbeResult
        return result.stdout.removesuffix("\n")

    async def _test(self, flag: str, path: str) -> bool:
        result = await self.session.execute(("test", flag, path), timeout=10)
        if result.exit_code not in (0, 1):
            raise InvalidProbeResult
        return result.exit_code == 0

    async def _resolve(self, path: str) -> str:
        resolved = await self._read("realpath", "-m", "--", path)
        if not resolved_directory(resolved):
            raise InvalidProbeResult
        return resolved

    async def _ports(self, plan: DeploymentPlan) -> tuple[int, ...]:
        files = ["/proc/net/tcp"]
        if await self._test("-e", "/proc/net/tcp6"):
            files.append("/proc/net/tcp6")
        output = await self._read(
            "awk", "-v", f"api={plan.api_port}", "-v", f"postgres={plan.postgres_port}",
            "-v", f"redis={plan.redis_port}", PORT_CHECK, *files,
        )
        lines = output.splitlines()
        if not lines or lines[-1] != "checked":
            raise InvalidProbeResult
        return tuple(sorted({_number(line) for line in lines[:-1]}))

    async def _inspect(self, plan: DeploymentPlan, architecture: str, targets: ResourceTargets) -> ServerDiagnostics:
        release = "/etc/os-release" if await self._test("-e", "/etc/os-release") else "/usr/lib/os-release"
        distribution, version = _release(await self._read("cat", release))
        memory = await self._read(
            "awk", '$3 == "kB" {if ($1 == "MemTotal:") total=$2; if ($1 == "MemAvailable:") avail=$2} '
            'END {print total; print avail}', "/proc/meminfo",
        )
        amounts = memory.splitlines()
        if len(amounts) != 2:
            raise InvalidProbeResult
        total, available = (_number(amount) * 1024 for amount in amounts)
        uid = _number(await self._read("id", "-u"))
        install_dir = await self._resolve(plan.install_dir)
        result = await self._read("sh", "-c", INSTALL_CHECK, "logwarden", install_dir)
        lines = result.splitlines()
        if len(lines) != 3 or lines[0] not in {"writable", "denied"}:
            raise InvalidProbeResult
        log_root = None
        readable = None
        if plan.log_source_root:
            log_root = await self._resolve(plan.log_source_root)
            readable = (
                await self._test("-d", plan.log_source_root)
                and await self._test("-r", plan.log_source_root)
                and await self._test("-x", plan.log_source_root)
            )
        return ServerDiagnostics(
            plan=plan, distribution=distribution, version=version, architecture=architecture, uid=uid,
            memory_bytes=total, memory_available_bytes=available, disk_free_bytes=_number(lines[2].strip()),
            install_dir=install_dir, install_writable=lines[0] == "writable",
            log_source_root=log_root, logs_readable=readable, busy_ports=await self._ports(plan), targets=targets,
        )

    async def inspect(self, plan: DeploymentPlan, targets: ResourceTargets = ResourceTargets()) -> ServerDiagnostics:
        try:
            platform = (await self._read("uname", "-sm")).split()
            if len(platform) != 2:
                raise InvalidProbeResult
            if platform[0] != "Linux":
                raise SSHError(FailureCode.UNSUPPORTED_SERVER)
            return await self._inspect(plan, platform[1], targets)
        except (InvalidProbeResult, ValidationError):
            raise SSHError(FailureCode.COMMAND_FAILED) from None

    async def run(
        self, state: DeploymentState, *, targets: ResourceTargets = ResourceTargets(),
        confirm_docker: ConfirmDocker | None = None,
    ) -> DeploymentState:
        if state.status != DeploymentStatus.RUNNING or state.step != DeploymentStep.DIAGNOSTICS:
            raise InvalidDeploymentTransition("Server diagnostics require an active diagnostics step")
        try:
            report = await self.inspect(state.plan, targets)
            if state.plan.update_existing and not report.blockers:
                installed = await check_update(self.session, report, confirm_docker)
                if installed is None:
                    return state.cancel()
                report = report.model_copy(update={"installed": installed})
        except SSHError as error:
            return state.fail(error.code)
        except (InvalidProbeResult, ValidationError):
            return state.fail(FailureCode.COMMAND_FAILED)
        return state.complete_diagnostics(report)
