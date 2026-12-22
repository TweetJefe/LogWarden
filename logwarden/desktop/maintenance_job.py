import asyncio
import tomllib
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

from pydantic import SecretStr

from logwarden.deployment.backups import BackupError, BackupOperation, BackupService
from logwarden.deployment.bundle import SOURCE_ROOT
from logwarden.deployment.docker_install import DockerRequest
from logwarden.deployment.engine import SSHDeploymentEngine
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.schemas import DeploymentPlan
from logwarden.deployment.service_control import ServiceAction, ServiceControl, ServiceError
from logwarden.deployment.ssh import AsyncSSHConnector
from logwarden.deployment.state import STEPS, DeploymentState, DeploymentStatus
from logwarden.deployment.uninstall import UninstallError, UninstallService
from logwarden.desktop.deployment_progress import ERRORS, completed_steps, describe, docker_text
from logwarden.desktop.server_profiles import ServerProfile
from logwarden.users.schemas import UserCreate


class MaintenanceJob:
    def __init__(self, profile: ServerProfile, request: dict):
        self.profile = profile
        self.operation = request["operation"]
        self.view = {"operation": self.operation, "status": "running", "serverId": str(profile.id)}
        self.pending = None
        self.backup_id = request.get("backupId")
        self.task = asyncio.create_task(self.run(request))

    def reply(self, request: dict):
        if not self.pending or self.pending.done() or request["token"] != self.view.get("token"):
            raise ValueError("This prompt has ended")
        answer = None
        if request["approve"] is True:
            if self.view["status"] == "admin":
                answer = UserCreate.model_validate(request["credentials"])
            elif request.get("phrase", "") == self.view["phrase"]:
                answer = True
            else:
                raise ValueError("Incorrect confirmation")
        self.pending.set_result(answer)
        self.view.update(status="running", token=None, phrase="", message="")

    async def ask(self, message, *, phrase="", admin=False):
        self.pending = asyncio.get_running_loop().create_future()
        self.view.update(status="admin" if admin else "confirm", message=message, phrase=phrase, token=uuid4().hex)
        try:
            async with asyncio.timeout(600):
                return await self.pending
        finally:
            self.pending = None

    def progress(self, state: DeploymentState):
        self.view.update(message=describe(state), done=completed_steps(state), total=len(STEPS))

    async def confirm(self, state: DeploymentState | DockerRequest):
        message = docker_text(state) if isinstance(state, DockerRequest) else describe(state)
        return await self.ask(message) is True

    async def admin(self, state):
        return await self.ask(describe(state.await_admin()), admin=True)

    async def run(self, request):
        try:
            phrase = request.get("passphrase")
            connector = AsyncSSHConnector(
                private_key=self.profile.private_key, passphrase=SecretStr(phrase) if phrase else None,
            )
            version = "installed"
            if self.operation in {"install", "update"}:
                version = tomllib.loads((SOURCE_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
            plan = DeploymentPlan(
                server=self.profile.server, api_port=self.profile.api_port, version=version,
                install_dir=self.profile.install_dir, update_existing=self.operation != "install",
            )
            status = await self.perform(connector, plan, request.get("sudo") is True)
            self.view.update(status=status, token=None)
        except SSHError as error:
            self.view.update(status="failed", message=ERRORS.get(error.code, "SSH operation failed."))
        except (ServiceError, UninstallError, BackupError) as error:
            self.view.update(status="failed", message=str(error))
        except FileExistsError:
            self.view.update(status="failed", message="Backup already exists on this device.")
        except Exception:
            self.view.update(status="failed", message="Operation interrupted. Check the server before retrying.")

    async def perform(self, connector, plan, sudo):
        operation = self.operation
        if operation in {"install", "update"}:
            state = await SSHDeploymentEngine(connector).deploy(
                plan, confirm=self.confirm, confirm_docker=self.confirm, request_admin=self.admin, on_progress=self.progress,
            )
            self.progress(state)
            return "succeeded" if state.status == DeploymentStatus.UP_TO_DATE else state.status.value
        if operation in {"status", "start", "stop"}:
            control = ServiceControl(connector, plan, allow_sudo=sudo)
            snapshot = await control.run()
            if operation != "status":
                message = f"{operation.title()} LogWarden {snapshot.installation.version} services?"
                if not await self.ask(message):
                    return "cancelled"
                snapshot = await control.run(ServiceAction(operation), snapshot)
            self.view.update(
                containers=[asdict(item) for item in snapshot.containers], version=snapshot.installation.version,
                canStart=snapshot.can_start, canStop=snapshot.can_stop,
            )
        elif operation in {"list", "create"}:
            service = BackupService(connector, plan, allow_sudo=sudo)
            if operation == "create" and not await self.ask("Create a PostgreSQL backup on this server?"):
                return "cancelled"
            items = await service.run(BackupOperation(operation))
            self.view["backups"] = [item.model_dump(mode="json", include={
                "id", "created_at", "version", "size", "kind",
            }) for item in items]
        elif operation in {"download", "restore"}:
            service = BackupService(connector, plan, allow_sudo=sudo)
            items = await service.run(BackupOperation.LIST)
            item = next((row for row in items if row.id == self.backup_id), None)
            if item is None:
                raise BackupError("Backup not found. Refresh the backup list.")
            if operation == "restore":
                phrase = item.id[-8:]
                if not await self.ask(f"Replace the current database with backup {item.id}? Services will restart.", phrase=phrase):
                    return "cancelled"
                await service.run(BackupOperation.RESTORE, backup=item, confirmation=phrase)
            else:
                destination = Path.home() / ".logwarden" / "backups" / f"{item.id}.dump"
                if not await self.ask(f"Save a private database backup at {destination}?"):
                    return "cancelled"
                destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                await service.run(BackupOperation.DOWNLOAD, backup=item, destination=destination)
                self.view["message"] = str(destination)
        elif operation in {"uninstall", "purge"}:
            service = UninstallService(connector, plan, allow_sudo=sudo)
            preview = await service.preview()
            purge = operation == "purge"
            phrase = preview.phrase(purge)
            warning = "Permanently delete PostgreSQL data and .env." if purge else "Keep PostgreSQL data and .env."
            if not await self.ask(f"Remove LogWarden {preview.installation.version} services? {warning}", phrase=phrase):
                return "cancelled"
            await service.remove(preview, confirmation=phrase, delete_database=purge)
        else:
            raise ValueError("Unknown operation")
        return "succeeded"

    async def close(self):
        if not self.task.done():
            self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
