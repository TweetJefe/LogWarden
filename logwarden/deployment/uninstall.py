import re
import shlex
from dataclasses import dataclass, field

from logwarden.deployment.contracts import RemoteConnector
from logwarden.deployment.diagnostics import InstalledRelease
from logwarden.deployment.docker_runtime import docker_command
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.schemas import DeploymentPlan
from logwarden.deployment.server_checks import ServerChecks
from logwarden.deployment.state import FailureCode
from logwarden.deployment.uninstall_script import UNINSTALL_SCRIPT
from logwarden.deployment.updates import existing_installation


class UninstallError(Exception):
    pass


FAILURES = {
    20: "Installation changed or could not be verified. Check the server again.",
    40: "Some services may have stopped. Containers and database have not been removed.",
    41: "Container or network removal is incomplete. Check the Docker project. The database has not been deleted.",
    42: "Services removed. Could not verify the PostgreSQL volume. Check the server.",
    43: "Services removed. Could not delete the PostgreSQL volume. The .env file was kept.",
    44: "Database deleted. Check the remaining .env file on the server.",
    75: "An operation is already running on the server. Try again later.",
}
UNKNOWN = "Uninstall outcome unknown. Check the server before trying again."


@dataclass(frozen=True)
class UninstallPreview:
    plan: DeploymentPlan
    installation: InstalledRelease
    inventory: str = field(repr=False)

    def phrase(self, delete_database: bool) -> str:
        project = self.installation.project
        return f"DELETE {project}" if delete_database else project


class UninstallService:
    def __init__(self, connector: RemoteConnector, plan: DeploymentPlan, *, allow_sudo: bool = False):
        self.connector = connector
        self.plan = plan
        self.allow_sudo = allow_sudo

    async def preview(self) -> UninstallPreview:
        return await self._execute("preview")

    async def remove(
        self, preview: UninstallPreview, *, confirmation: str, delete_database: bool = False,
    ) -> None:
        if preview.plan != self.plan or type(delete_database) is not bool:
            raise UninstallError(FAILURES[20])
        if confirmation != preview.phrase(delete_database):
            raise UninstallError("Confirmation text does not match.")
        await self._execute("purge" if delete_database else "keep", preview)

    async def _execute(self, action: str, preview: UninstallPreview | None = None) -> UninstallPreview:
        async def consent(request):
            return self.allow_sudo is True

        async with self.connector.connect(self.plan.server) as session:
            report = await ServerChecks(session).inspect(self.plan)
            if report.blockers:
                raise UninstallError("Check server compatibility, directory permissions, and available disk space.")
            current = await existing_installation(
                session, report, consent if self.allow_sudo else None, allow_stopped=True,
            )
            if current is None or (preview and current != preview.installation):
                raise UninstallError(FAILURES[20])
            ids = "\n".join((current.api_id, current.postgres_id, current.redis_id))
            script = "docker() { " + shlex.join(docker_command(current.use_sudo)) + ' "$@"; }\n' + UNINSTALL_SCRIPT
            try:
                result = await session.execute((
                    "/usr/bin/env", "-i", "PATH=/usr/bin:/bin", "/usr/bin/flock", "-n", "-E", "75",
                    report.install_dir, "/bin/sh", "-eu", "-c", script, "logwarden", report.install_dir,
                    current.project, current.environment_digest, ids, action, preview.inventory if preview else "",
                ), timeout=300)
            except SSHError:
                if preview:
                    raise UninstallError(UNKNOWN) from None
                raise
            if result.exit_code:
                fallback = UNKNOWN if preview else FAILURES[20]
                raise UninstallError(FAILURES.get(result.exit_code, fallback))
            answer = result.stdout.removesuffix("\n")
            if preview:
                if answer != action:
                    raise UninstallError(UNKNOWN)
                return preview
            if not re.fullmatch(r"[a-f0-9]{64}", answer):
                raise SSHError(FailureCode.INSTALLATION_MISMATCH)
            return UninstallPreview(self.plan, current, answer)
