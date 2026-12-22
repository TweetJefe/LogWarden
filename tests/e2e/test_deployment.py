import asyncio
import hashlib
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from logwarden.deployment.backups import BackupError, BackupOperation, BackupService
from logwarden.deployment.bundle import SOURCE_ROOT, build_bundle
from logwarden.deployment.docker_runtime import docker_command
from logwarden.deployment.engine import SSHDeploymentEngine
from logwarden.deployment.service_control import ServiceAction, ServiceControl
from logwarden.deployment.state import ConfigurationStatus, DeploymentStatus
from logwarden.deployment.tunnel import open_api_tunnel
from logwarden.deployment.uninstall import UninstallService
from logwarden.desktop.api import DesktopApi
from logwarden.incidents.schemas import IncidentCreate
from logwarden.users.enums import AdminBootstrapStatus
from logwarden.users.schemas import UserCreate
from tests.e2e.deployment import REVISION, VERSION, make_upgrade, ssh_target, temporary_installation


def test_upgrade_bundle_is_a_separate_release(tmp_path):
    version = make_upgrade(tmp_path)
    release = build_bundle(version, root=tmp_path).release
    original = build_bundle(VERSION).release
    assert release.version != original.version
    assert release.file_count == original.file_count + 1
    assert release.sha256 != original.sha256


async def deploy(connector, plan, admin, source=SOURCE_ROOT, expected=DeploymentStatus.SUCCEEDED):
    async def confirm(state):
        assert state.diagnostics.install_dir == plan.install_dir
        assert (state.diagnostics.installed is not None) == plan.update_existing
        return True

    async def bootstrap(state):
        assert not plan.update_existing
        return admin

    engine = SSHDeploymentEngine(connector, source_root=source)
    result = await engine.deploy(
        plan, confirm=confirm, request_admin=bootstrap, on_progress=lambda state: None,
    )
    assert result.status == expected, (result.step, result.failure)
    if expected == DeploymentStatus.SUCCEEDED:
        assert result.admin == (AdminBootstrapStatus.EXISTING if plan.update_existing else AdminBootstrapStatus.CREATED)
        assert result.configuration == (ConfigurationStatus.REUSED if plan.update_existing else ConfigurationStatus.CREATED)
    return result


@asynccontextmanager
async def signed_in(connector, plan, admin):
    async with open_api_tunnel(connector, plan) as url:
        client = DesktopApi(url)
        profile = await asyncio.to_thread(client.login, admin.username, admin.password.get_secret_value())
        try:
            assert profile.username == admin.username
            yield client
        finally:
            await asyncio.to_thread(client.logout)


async def create_incident(client, description):
    data = IncidentCreate(service_name="payments", description=description, error_code=500)
    return await asyncio.to_thread(client.create_incident, data)


async def verify_removal(session, project):
    docker = docker_command(use_sudo=False)
    images = await session.execute((
        *docker, "image", "ls", "--filter", f"label=com.docker.compose.project={project}",
        "--format", "{{.Repository}}:{{.Tag}}",
    ), timeout=20)
    assert images.exit_code == 0
    expected = {f"{project}-{service}:latest" for service in ("api", "migrations", "worker", "beat")}
    tags = expected.intersection(images.stdout.splitlines())
    if tags:
        removed = await session.execute((*docker, "image", "rm", *sorted(tags)), timeout=60)
        assert removed.exit_code == 0
    for resource in ("container", "network", "volume"):
        args = ("--all",) if resource == "container" else ()
        result = await session.execute((
            *docker, resource, "ls", *args,
            "--quiet", "--filter", f"label=com.docker.compose.project={project}",
        ), timeout=20)
        assert result.exit_code == 0 and not result.stdout.strip()


@pytest.mark.skipif(os.getenv("LOGWARDEN_E2E_DEPLOYMENT") != "1", reason="Requires a disposable SSH deployment target")
@pytest.mark.anyio
async def test_ssh_deployment_lifecycle(tmp_path):
    server, connector = ssh_target()
    admin = UserCreate(username="e2e_admin", password=secrets.token_urlsafe(32))
    source = tmp_path / "upgrade"
    version = make_upgrade(source)
    async with temporary_installation(server, connector) as plan:
        initial = await deploy(connector, plan, admin)
        current = plan.model_copy(update={"version": version, "update_existing": True})
        control = ServiceControl(connector, current)
        before = await control.run()
        assert before.ready and before.installation.digest == initial.release.sha256
        async with signed_in(connector, plan, admin) as client:
            saved = await create_incident(client, "Before upgrade")

        backups = BackupService(connector, current)
        previous, = await backups.run(BackupOperation.CREATE)
        update = await deploy(connector, current, admin, source)
        after = await control.run()
        assert after.ready and after.installation.version == version
        assert after.installation.digest == update.release.sha256
        assert after.installation.api_id != before.installation.api_id
        assert after.installation.postgres_id == before.installation.postgres_id
        assert after.installation.redis_id == before.installation.redis_id
        await deploy(connector, current, admin, source, DeploymentStatus.UP_TO_DATE)
        assert await control.run() == after
        async with signed_in(connector, current, admin) as client:
            assert await asyncio.to_thread(client.incident, saved.id) == saved

        with pytest.raises(BackupError, match="Alembic revision"):
            await backups.run(BackupOperation.RESTORE, backup=previous, confirmation=previous.id[-8:])
        snapshot, = await backups.run(BackupOperation.CREATE)
        assert snapshot.revision == REVISION and previous.revision != REVISION
        with TemporaryDirectory(dir=tmp_path) as downloads:
            dump = Path(downloads) / "database.dump"
            await backups.run(BackupOperation.DOWNLOAD, backup=snapshot, destination=dump)
            assert dump.stat().st_size == snapshot.size
            assert hashlib.sha256(dump.read_bytes()).hexdigest() == snapshot.sha256
        async with signed_in(connector, current, admin) as client:
            later = await create_incident(client, "After backup")
            assert await asyncio.to_thread(client.incident, later.id) == later

        safety, = await backups.run(BackupOperation.RESTORE, backup=snapshot, confirmation=snapshot.id[-8:])
        assert safety.kind == "safety"
        items = await backups.run(BackupOperation.LIST)
        assert {item.id for item in items} == {previous.id, snapshot.id, safety.id}
        idle = await control.run(ServiceAction.STOP, await control.run())
        assert idle.stopped
        restarted = await control.run(ServiceAction.START, idle)
        assert restarted.ready and restarted.inventory == after.inventory
        async with signed_in(connector, current, admin) as client:
            assert await asyncio.to_thread(client.incidents, 0) == [saved]

        await backups.run(BackupOperation.RESTORE, backup=safety, confirmation=safety.id[-8:])
        async with signed_in(connector, current, admin) as client:
            recovered = await asyncio.to_thread(client.incidents, 0)
            assert {incident.id for incident in recovered} == {saved.id, later.id}

        uninstall = UninstallService(connector, current)
        preview = await uninstall.preview()
        assert preview.installation == restarted.installation
        await uninstall.remove(preview, confirmation=preview.phrase(True), delete_database=True)
        async with connector.connect(server) as session:
            await verify_removal(session, preview.installation.project)
