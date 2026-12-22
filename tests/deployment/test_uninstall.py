import pytest

from logwarden.deployment.contracts import CommandResult
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.state import FailureCode
from logwarden.deployment.uninstall import UninstallError, UninstallService
from logwarden.deployment.uninstall_script import UNINSTALL_SCRIPT
from tests.deployment.test_updates import PROJECT, UPGRADE, InstalledServer

pytestmark = pytest.mark.anyio


class Remote(InstalledServer):
    inventory = "f" * 64
    status = 0
    response = None

    async def execute(self, argv, *, timeout, stdin=None):
        if "inspect" in argv and "--format" in argv:
            assert ("-n" in argv) == self.needs_sudo
            assert "HostConfig.PortBindings" in argv[-4]
            return CommandResult(0, self.metadata(), "")
        if "/usr/bin/flock" in argv:
            assert argv[-8].endswith(UNINSTALL_SCRIPT)
            assert ("sudo" in argv[-8]) == self.needs_sudo
            assert argv[-6:-3] == (self.root, self.project, self.env_digest)
            assert argv[-3] == "\n".join((self.api_id, self.postgres_id, "3" * 64))
            assert timeout == 300 and stdin is None
            action, expected = argv[-2:]
            self.record(action)
            if action == "preview":
                assert not expected
                return CommandResult(0, self.inventory + "\n", "")
            assert action in ("keep", "purge")
            if expected != self.inventory:
                return CommandResult(20, "", "")
            return CommandResult(self.status, self.response or action + "\n", "sensitive server output")
        return await super().execute(argv, timeout=timeout, stdin=stdin)


async def test_default_preserves_database_and_rechecks_installation():
    remote = Remote()
    service = UninstallService(remote, UPGRADE)
    preview = await service.preview()
    assert remote.actions[-1] == "preview" and not remote.open
    await service.remove(preview, confirmation=PROJECT)
    assert remote.actions.count("identify") == 2 and remote.actions[-1] == "keep"
    assert not remote.open


@pytest.mark.parametrize(("delete", "confirmation"), [
    (True, PROJECT), (False, "DELETE " + PROJECT), (False, ""), (True, "DELETE other"), ("false", PROJECT),
])
async def test_confirmation_must_match_action_and_project(delete, confirmation):
    remote = Remote()
    service = UninstallService(remote, UPGRADE)
    preview = await service.preview()
    with pytest.raises(UninstallError):
        await service.remove(preview, confirmation=confirmation, delete_database=delete)
    assert len(remote.connections) == 1


async def test_purge_requires_explicit_sudo_consent_when_needed():
    remote = Remote()
    remote.needs_sudo = True
    with pytest.raises(SSHError) as error:
        await UninstallService(remote, UPGRADE).preview()
    assert error.value.code == FailureCode.DOCKER_CONFIRMATION_REQUIRED
    service = UninstallService(remote, UPGRADE, allow_sudo=True)
    preview = await service.preview()
    await service.remove(preview, confirmation="DELETE " + PROJECT, delete_database=True)
    assert remote.actions[-1] == "purge"


@pytest.mark.parametrize("attribute", ["api_id", "postgres_id", "env_digest", "inventory", "volume"])
async def test_changed_resources_abort_uninstall(attribute):
    remote = Remote()
    service = UninstallService(remote, UPGRADE)
    preview = await service.preview()
    setattr(remote, attribute, "9" * 64)
    with pytest.raises((UninstallError, SSHError)):
        await service.remove(preview, confirmation=PROJECT)
    assert not remote.open
    if attribute != "inventory":
        assert "keep" not in remote.actions


async def test_preview_cannot_be_used_with_another_profile():
    remote = Remote()
    preview = await UninstallService(remote, UPGRADE).preview()
    other = UPGRADE.model_copy(update={"install_dir": "/opt/other"})
    with pytest.raises(UninstallError):
        await UninstallService(remote, other).remove(preview, confirmation=PROJECT)
    assert len(remote.connections) == 1


@pytest.mark.parametrize("status", [0, 20, 40, 41, 42, 43, 44, 75, 255])
async def test_unconfirmed_result_is_never_success(status):
    remote = Remote()
    service = UninstallService(remote, UPGRADE)
    preview = await service.preview()
    remote.status = status
    remote.response = "sensitive server output"
    with pytest.raises(UninstallError) as error:
        await service.remove(preview, confirmation="DELETE " + PROJECT, delete_database=True)
    assert "sensitive" not in str(error.value)
    assert not remote.open


async def test_lost_connection_after_confirmation_reports_unknown_result():
    from logwarden.deployment.uninstall import UNKNOWN

    remote = Remote()
    service = UninstallService(remote, UPGRADE)
    preview = await service.preview()
    remote.fail_at = "keep"
    with pytest.raises(UninstallError) as error:
        await service.remove(preview, confirmation=PROJECT)
    assert str(error.value) == UNKNOWN
    assert remote.actions.count("keep") == 1 and not remote.open


async def test_invalid_preview_does_not_authorize_removal():
    remote = Remote()
    remote.inventory = "sensitive server output"
    with pytest.raises(SSHError) as error:
        await UninstallService(remote, UPGRADE).preview()
    assert error.value.code == FailureCode.INSTALLATION_MISMATCH
    assert "sensitive" not in str(error.value)
    assert remote.actions[-1] == "preview"
