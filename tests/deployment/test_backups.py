from pathlib import PurePosixPath
from unittest.mock import AsyncMock

import pytest

from logwarden.deployment.backups import BackupError, BackupOperation, BackupService, parse_backups
from logwarden.deployment.contracts import CommandResult
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.state import FailureCode
from tests.deployment.test_updates import PROJECT, UPGRADE, InstalledServer

pytestmark = pytest.mark.anyio
IDENTIFIER = "a" * 32
CHECKSUM = "b" * 64
ENVIRONMENT = "e" * 64


def metadata(identifier=IDENTIFIER, kind="manual", created=1700000000):
    return f"{identifier}|{created}|{kind}|0.0.9|ab12|1024|{CHECKSUM}|{PROJECT}|{ENVIRONMENT}\n"


class Remote(InstalledServer):
    response = None
    status = 0

    async def execute(self, argv, *, timeout, stdin=None):
        if "inspect" in argv and "--format" in argv:
            assert ("-n" in argv) == self.needs_sudo
            assert "HostConfig.PortBindings" in argv[-4]
            return CommandResult(0, self.metadata(), "")
        if "/usr/bin/flock" in argv:
            operation, token, selected, digest = argv[-4:]
            self.record(operation)
            assert ("sudo" in argv[-11]) == self.needs_sudo
            assert argv[-5] == "\n".join((self.api_id, self.postgres_id, "3" * 64))
            assert argv[-6] == self.env_digest
            assert timeout == 1800 and stdin is None
            if operation in ("download", "restore"):
                assert selected == IDENTIFIER and digest == CHECKSUM
            else:
                assert not selected and not digest
            result = self.response
            if result is None:
                result = metadata(token, "safety" if operation == "restore" else "manual")
            return CommandResult(self.status, result, "sensitive server output")
        return await super().execute(argv, timeout=timeout, stdin=stdin)


async def test_list_create_and_download(tmp_path):
    remote = Remote()
    remote.download = AsyncMock()
    service = BackupService(remote, UPGRADE)
    remote.response = ""
    assert await service.run(BackupOperation.LIST) == ()
    remote.response = metadata() + metadata("c" * 32, "safety", 1700000010)
    safety, manual = await service.run(BackupOperation.LIST)
    assert safety.kind == "safety" and manual.id == IDENTIFIER
    remote.response = None
    created, = await service.run(BackupOperation.CREATE)
    assert created.kind == "manual" and created.id != manual.id
    destination = tmp_path / "copy.dump"
    await service.run(BackupOperation.DOWNLOAD, backup=manual, destination=destination)
    remote.download.assert_awaited_once_with(
        PurePosixPath(UPGRADE.install_dir) / "backups" / f"{manual.id}.dump",
        destination, size=1024, sha256=CHECKSUM,
    )
    assert not remote.open


async def test_restore_requires_explicit_confirmation_and_verifies_api(api_server):
    remote = Remote(api_server)
    service = BackupService(remote, UPGRADE)
    backup, = parse_backups(metadata(), PROJECT)
    for code in ("", "bad-code"):
        with pytest.raises(BackupError):
            await service.run(BackupOperation.RESTORE, backup=backup, confirmation=code)
    assert not remote.connections
    safety, = await service.run(BackupOperation.RESTORE, backup=backup, confirmation=backup.id[-8:])
    assert safety.kind == "safety" and safety.id != backup.id
    assert remote.actions.count("restore") == 1
    assert api_server.paths == ["/health", "/ready"] and not remote.open


async def test_sudo_must_be_authorized():
    remote = Remote()
    remote.needs_sudo = True
    with pytest.raises(SSHError) as error:
        await BackupService(remote, UPGRADE).run(BackupOperation.CREATE)
    assert error.value.code == FailureCode.DOCKER_CONFIRMATION_REQUIRED
    assert "create" not in remote.actions
    await BackupService(remote, UPGRADE, allow_sudo=True).run(BackupOperation.CREATE)
    assert remote.actions.count("create") == 1


@pytest.mark.parametrize("field", ["env_digest", "volume"])
async def test_changed_installation_blocks_restore(field):
    remote = Remote()
    setattr(remote, field, "d" * 64)
    backup, = parse_backups(metadata(), PROJECT)
    with pytest.raises((SSHError, BackupError)):
        await BackupService(remote, UPGRADE).run(BackupOperation.RESTORE, backup=backup, confirmation=backup.id[-8:])
    assert "restore" not in remote.actions


@pytest.mark.parametrize("output", [
    metadata("../outside"), metadata() * 2, metadata().replace(PROJECT, "logwarden-" + "0" * 16),
    metadata().replace(CHECKSUM, "bad"), metadata(kind="invalid"), metadata() + "sensitive server output",
])
async def test_invalid_inventory_is_not_displayed(output):
    remote = Remote()
    remote.response = output
    with pytest.raises(BackupError) as error:
        await BackupService(remote, UPGRADE).run(BackupOperation.LIST)
    assert "sensitive" not in str(error.value)


@pytest.mark.parametrize("status", [20, 21, 30, 31, 32, 33, 34, 35, 36, 37, 39, 75])
async def test_failed_restore_does_not_report_success_or_expose_output(status):
    remote = Remote()
    remote.status = status
    backup, = parse_backups(metadata(), PROJECT)
    with pytest.raises(BackupError) as error:
        await BackupService(remote, UPGRADE).run(BackupOperation.RESTORE, backup=backup, confirmation=backup.id[-8:])
    assert "sensitive" not in str(error.value)
    assert "tunnel" not in remote.actions and not remote.open


async def test_create_rejects_stale_response():
    remote = Remote()
    remote.response = metadata()
    with pytest.raises(BackupError):
        await BackupService(remote, UPGRADE).run(BackupOperation.CREATE)
