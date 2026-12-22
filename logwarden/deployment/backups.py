import shlex
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from logwarden.deployment.backup_script import BACKUP_SCRIPT
from logwarden.deployment.contracts import RemoteConnector
from logwarden.deployment.docker_runtime import docker_command
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.schemas import DeploymentPlan
from logwarden.deployment.server_checks import ServerChecks
from logwarden.deployment.state import FailureCode
from logwarden.deployment.tunnel import verified_tunnel
from logwarden.deployment.updates import existing_installation


class BackupOperation(StrEnum):
    LIST = "list"
    CREATE = "create"
    DOWNLOAD = "download"
    RESTORE = "restore"


class BackupError(Exception):
    pass


class Backup(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    id: str = Field(pattern=r"^[a-f0-9]{32}$")
    created_at: int = Field(gt=0, lt=32_503_680_000)
    kind: Literal["manual", "safety"]
    version: str = Field(pattern=r"^v?[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}$")
    revision: str = Field(pattern=r"^[A-Za-z0-9_]{1,64}$")
    size: int = Field(gt=0, lt=2**63)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    project: str = Field(pattern=r"^logwarden-[a-f0-9]{16}$")
    environment_digest: str = Field(pattern=r"^[a-f0-9]{64}$", repr=False)


FAILURES = {
    20: "Installation changed. Check the profile and refresh the list.",
    21: "Check ownership and permissions for backup directories and files.",
    30: "Backup missing or corrupted. Check the files on the server.",
    31: "Check that .env and the Alembic revision match and that an active administrator exists.",
    32: "Could not create a backup. Check PostgreSQL and available disk space.",
    33: "Could not restore the backup to a temporary database. The live database is unchanged.",
    34: "Could not stop services. Check the installation status.",
    35: "Could not switch databases. Check active PostgreSQL connections.",
    36: "Database replaced, but service startup could not be verified. Check the server.",
    37: "Database restored. After verification, remove the remaining database with the lw_before prefix.",
    75: "An operation is already running on the server. Try again later.",
}
UNKNOWN = "Operation outcome unknown. Check the server and refresh the list before trying again."


def parse_backups(output: str, project: str) -> tuple[Backup, ...]:
    try:
        items = [
            Backup.model_validate(dict(zip(Backup.model_fields, line.split("|"), strict=True)))
            for line in output.splitlines()
        ]
        if len({item.id for item in items}) != len(items) or any(item.project != project for item in items):
            raise ValueError
    except ValueError:
        raise BackupError("Invalid backup list.") from None
    return tuple(sorted(items, key=lambda item: item.created_at, reverse=True))


class BackupService:
    def __init__(self, connector: RemoteConnector, plan: DeploymentPlan, *, allow_sudo: bool = False):
        self.connector = connector
        self.plan = plan
        self.allow_sudo = allow_sudo

    async def run(
        self, operation: BackupOperation, *, backup: Backup | None = None,
        destination: Path | None = None, confirmation: str = "",
    ) -> tuple[Backup, ...]:
        operation = BackupOperation(operation)
        if (operation in (BackupOperation.DOWNLOAD, BackupOperation.RESTORE)) != (backup is not None):
            raise BackupError("Check the selected backup.")
        if operation == BackupOperation.RESTORE and confirmation != backup.id[-8:]:
            raise BackupError("Enter the last 8 characters of the backup ID.")
        if operation == BackupOperation.DOWNLOAD and (not destination or not destination.is_absolute()):
            raise BackupError("Choose where to save the backup.")

        async def consent(request):
            return self.allow_sudo is True

        async with self.connector.connect(self.plan.server) as session:
            report = await ServerChecks(session).inspect(self.plan)
            if report.blockers:
                raise BackupError("Check server compatibility, directory permissions, and available disk space.")
            current = await existing_installation(
                session, report, consent if self.allow_sudo else None, allow_stopped=True,
            )
            if current is None or (backup and backup.project != current.project):
                raise SSHError(FailureCode.INSTALLATION_MISMATCH)
            if operation == BackupOperation.RESTORE and backup.environment_digest != current.environment_digest:
                raise BackupError(FAILURES[31])
            token = uuid4().hex
            script = "docker() { " + shlex.join(docker_command(current.use_sudo)) + ' "$@"; }\n' + BACKUP_SCRIPT
            ids = "\n".join((current.api_id, current.postgres_id, current.redis_id))
            try:
                result = await session.execute((
                    "/usr/bin/env", "-i", "PATH=/usr/bin:/bin", "/usr/bin/flock", "-n", "-E", "75",
                    report.install_dir, "/bin/sh", "-eu", "-c", script, "logwarden", report.install_dir,
                    current.project, current.version, current.environment_digest, ids, operation.value, token,
                    backup.id if backup else "", backup.sha256 if backup else "",
                ), timeout=1800)
            except SSHError:
                if operation == BackupOperation.RESTORE:
                    raise BackupError(UNKNOWN) from None
                raise
            if result.exit_code:
                raise BackupError(FAILURES.get(result.exit_code, UNKNOWN))
            if operation == BackupOperation.DOWNLOAD:
                source = PurePosixPath(report.install_dir) / "backups" / f"{backup.id}.dump"
                await session.download(source, destination, size=backup.size, sha256=backup.sha256)
                return ()
            if operation == BackupOperation.RESTORE:
                try:
                    async with verified_tunnel(session, self.plan.api_port):
                        pass
                except SSHError:
                    raise BackupError(FAILURES[36]) from None
            items = parse_backups(result.stdout, current.project)
            if operation != BackupOperation.LIST:
                kind = "manual" if operation == BackupOperation.CREATE else "safety"
                if (
                    len(items) != 1 or items[0].id != token or items[0].kind != kind
                    or items[0].environment_digest != current.environment_digest or items[0].version != current.version
                ):
                    raise BackupError(UNKNOWN)
            return items
