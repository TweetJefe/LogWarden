import re
from dataclasses import dataclass, field
from enum import StrEnum

from logwarden.deployment.contracts import RemoteConnector
from logwarden.deployment.diagnostics import InstalledRelease
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.inventory import INSPECT_PROJECT, maintenance_command
from logwarden.deployment.schemas import DeploymentPlan
from logwarden.deployment.server_checks import ServerChecks
from logwarden.deployment.state import FailureCode
from logwarden.deployment.updates import existing_installation

CONTROL_SCRIPT = INSPECT_PROJECT + r"""
state_format='{{index .Config.Labels "com.docker.compose.service"}}|{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}|{{.State.ExitCode}}'
wait_healthy() {
    for attempt in $(seq 1 60); do
        health=$(docker container inspect --format '{{.State.Health.Status}}' "$@") || exit 51
        if [ "$(printf '%s\n' "$health" | grep -cx healthy)" = "$#" ]; then
            return 0
        fi
        sleep 2
    done
    exit 51
}
if [ "$action" != status ]; then
    [ "$inventory" = "$expected_inventory" ] || exit 20
    check_root
    migration=$(docker container inspect --format "$state_format" "$6") || exit 20
    case "$action" in
        start)
            [ "$migration" = 'migrations|exited|none|0' ] || exit 52
            docker container start "$2" "$3" >/dev/null || exit 51
            wait_healthy "$2" "$3"
            docker container start "$1" "$4" "$5" >/dev/null || exit 51
            wait_healthy "$1" "$4" "$5"
            ;;
        stop)
            case "$migration" in "migrations|exited|"*|"migrations|created|"*) ;; *) exit 55 ;; esac
            docker container stop --timeout 60 "$5" "$1" "$4" >/dev/null || exit 53
            docker container stop --timeout 60 "$3" "$2" >/dev/null || exit 53
            ;;
        *) exit 20 ;;
    esac
fi
printf '%s\n' "$inventory"
docker container inspect --format "$state_format" "$@" || exit 54
""".rstrip()

SERVICES = ("api", "postgres", "redis", "worker", "beat", "migrations")
STATES = {"created", "running", "paused", "restarting", "removing", "exited", "dead"}
HEALTH = {"none", "starting", "healthy", "unhealthy"}
UNKNOWN = "Could not verify the result. Refresh the server status before trying again."
FAILURES = {
    20: "Installation changed or could not be verified. Check the server again.",
    51: "Some services did not become healthy. Refresh the status and check the container logs.",
    52: "Migrations did not finish successfully. Check the installation before starting services.",
    53: "Some services may still be running. Refresh the status and check Docker.",
    54: UNKNOWN,
    55: "Wait for migrations to finish before stopping services.",
    75: "Another operation is running in this directory. Try again later.",
}


class ServiceError(Exception):
    pass


class ServiceAction(StrEnum):
    STATUS = "status"
    START = "start"
    STOP = "stop"


@dataclass(frozen=True)
class ContainerStatus:
    name: str
    state: str
    health: str
    exit_code: int

    @property
    def ready(self):
        if self.name == "migrations":
            return self.state == "exited" and self.exit_code == 0
        return self.state == "running" and self.health == "healthy"

    @property
    def stopped(self):
        return self.state in {"exited", "created"}


@dataclass(frozen=True)
class ServiceSnapshot:
    plan: DeploymentPlan
    installation: InstalledRelease
    inventory: str = field(repr=False)
    containers: tuple[ContainerStatus, ...]

    @property
    def ready(self):
        return all(item.ready for item in self.containers)

    @property
    def stopped(self):
        return all(item.stopped for item in self.containers)

    @property
    def can_start(self):
        services = self.containers[:-1]
        return (
            self.containers[-1].ready
            and any(item.stopped for item in services)
            and all(item.stopped or item.state == "running" for item in services)
        )

    @property
    def can_stop(self):
        return self.containers[-1].stopped and not self.stopped

    @classmethod
    def parse(cls, plan: DeploymentPlan, current: InstalledRelease, output: str):
        try:
            inventory, *rows = output.splitlines()
            if not re.fullmatch(r"[a-f0-9]{64}", inventory):
                raise ValueError
            containers = []
            for name, row in zip(SERVICES, rows, strict=True):
                service, state, health, code = row.split("|")
                if service != name or state not in STATES or health not in HEALTH or not re.fullmatch("[0-9]{1,3}", code):
                    raise ValueError
                containers.append(ContainerStatus(name, state, health, int(code)))
            return cls(plan, current, inventory, tuple(containers))
        except ValueError:
            raise ServiceError(UNKNOWN) from None


class ServiceControl:
    def __init__(self, connector: RemoteConnector, plan: DeploymentPlan, *, allow_sudo: bool = False):
        self.connector = connector
        self.plan = plan
        self.allow_sudo = allow_sudo

    async def run(
        self, action: ServiceAction = ServiceAction.STATUS, snapshot: ServiceSnapshot | None = None,
    ) -> ServiceSnapshot:
        action = ServiceAction(action)
        if action != ServiceAction.STATUS:
            if snapshot is None or snapshot.plan != self.plan:
                raise ServiceError(FAILURES[20])
            if action == ServiceAction.START and not snapshot.can_start:
                raise ServiceError("Check migration status and refresh the list of stopped services.")
            if action == ServiceAction.STOP and not snapshot.can_stop:
                raise ServiceError("Services are already stopped." if snapshot.stopped else FAILURES[55])

        async def consent(request):
            return self.allow_sudo is True

        async with self.connector.connect(self.plan.server) as session:
            report = await ServerChecks(session).inspect(self.plan)
            if report.blockers:
                raise ServiceError("Check server compatibility, directory permissions, and available disk space.")
            current = await existing_installation(
                session, report, consent if self.allow_sudo else None, allow_stopped=True,
            )
            if current is None or (snapshot and current != snapshot.installation):
                raise SSHError(FailureCode.INSTALLATION_MISMATCH)
            command = maintenance_command(
                report.install_dir, current, CONTROL_SCRIPT, action.value, snapshot.inventory if snapshot else "",
            )
            try:
                result = await session.execute(command, timeout=300 if action != ServiceAction.STATUS else 45)
            except SSHError:
                if action != ServiceAction.STATUS:
                    raise ServiceError(UNKNOWN) from None
                raise
            if result.exit_code:
                raise ServiceError(FAILURES.get(result.exit_code, UNKNOWN))
            after = ServiceSnapshot.parse(self.plan, current, result.stdout)
            if snapshot and after.inventory != snapshot.inventory:
                raise ServiceError(UNKNOWN)
            if action == ServiceAction.START and not after.ready:
                raise ServiceError(FAILURES[51])
            if action == ServiceAction.STOP and not after.stopped:
                raise ServiceError(FAILURES[53])
            return after
