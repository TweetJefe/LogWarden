import asyncio
import hashlib
import subprocess
import sys
import tomllib
from pathlib import PurePosixPath
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from logwarden.deployment.bundle import SOURCE_ROOT, Release, build_bundle
from logwarden.deployment.configuration import configuration_command
from logwarden.deployment.contracts import CommandResult
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.state import (
    ConfigurationStatus,
    DeploymentState,
    DeploymentStatus,
    DeploymentStep,
    FailureCode,
    InvalidDeploymentTransition,
)
from logwarden.deployment.upload import ReleaseUpload, publish_command
from tests.deployment.support import configuring

VERSION = tomllib.loads((SOURCE_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
CHECKED = CommandResult(0, "reused\n", "")
VERIFIED = CommandResult(0, "verified\n", "")


def uploading(**options):
    return configuring(version=VERSION, **options).complete_configuration(ConfigurationStatus.CREATED)


@pytest.mark.anyio
async def test_upload_through_real_sftp_and_advance_only_after_verification(server):
    state = uploading(install_dir="/team's service")
    target = server.root / "team's service"
    target.mkdir()
    env = target / ".env"
    env.write_bytes(b"preserved")
    async with server.connector.connect(server.target) as session:
        session.execute = AsyncMock(side_effect=[CHECKED, VERIFIED])
        ready = await ReleaseUpload(session).run(state)
    assert ready.step == DeploymentStep.START_SERVICES and ready.status == DeploymentStatus.RUNNING
    assert ready.id == state.id and ready.docker == state.docker and ready.configuration == state.configuration
    assert DeploymentState.model_validate_json(ready.model_dump_json()) == ready
    assert ready.cancel().release == ready.release
    with pytest.raises(InvalidDeploymentTransition):
        ready.complete_step(DeploymentStep.START_SERVICES)
    assert env.read_bytes() == b"preserved" and server.permissions == [0o600]
    archive, = target.glob("*.tar.gz")
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == ready.release.sha256
    assert archive.stat().st_size == ready.release.size_bytes
    check, publish = session.execute.await_args_list
    assert check.args[0] == configuration_command(state.diagnostics, verify_only=True)
    assert publish.args[0] == publish_command(PurePosixPath(state.plan.install_dir) / archive.name, ready.release)
    assert state.plan.install_dir not in publish.args[0][3]


@pytest.mark.anyio
@pytest.mark.parametrize(("exit_code", "message", "code"), [
    (20, "", FailureCode.CONFIGURATION_CONFLICT),
    (21, "", FailureCode.PERMISSION_DENIED),
    (22, "", FailureCode.CHECKSUM_MISMATCH),
    (23, "", FailureCode.RELEASE_CONFLICT),
    (1, "verified", FailureCode.TRANSFER_FAILED),
    (0, "unexpected", FailureCode.TRANSFER_FAILED),
])
async def test_publish_errors_stop_before_start(exit_code, message, code):
    session = AsyncMock()
    session.execute.side_effect = [CHECKED, CommandResult(exit_code, message, "private stderr")]
    failed = await ReleaseUpload(session).run(uploading())
    assert failed.failure == code and failed.step == DeploymentStep.UPLOAD
    assert "private" not in failed.model_dump_json() and failed.release is None


@pytest.mark.anyio
async def test_invalid_sources_configuration_and_overlapping_logs_prevent_transfer(tmp_path):
    session = AsyncMock()
    assert (await ReleaseUpload(session, source_root=tmp_path).run(uploading())).failure == FailureCode.BUNDLE_INVALID
    conflict = uploading(log_source_root="/opt/logwarden/releases")
    assert (await ReleaseUpload(session).run(conflict)).failure == FailureCode.CONFIGURATION_CONFLICT
    session.execute.assert_not_awaited()
    session.execute.return_value = CommandResult(20, "", "")
    assert (await ReleaseUpload(session).run(uploading())).failure == FailureCode.CONFIGURATION_CONFLICT
    session.upload.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize("during", ["transfer", "publish", "cancel"])
async def test_transport_failure_cleans_only_generated_archive(during):
    session = AsyncMock()
    error = SSHError(FailureCode.TIMEOUT)
    if during == "publish":
        session.execute.side_effect = [CHECKED, error, SSHError(FailureCode.CONNECTION)]
    else:
        session.upload.side_effect = error if during == "transfer" else asyncio.CancelledError
        session.execute.return_value = CHECKED
    service = ReleaseUpload(session)
    if during == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await service.run(uploading())
    else:
        assert (await service.run(uploading())).failure == FailureCode.TIMEOUT
    archive = session.upload.await_args.args[1]
    assert archive.name.startswith(".logwarden-") and archive.name.endswith(".tar.gz")
    assert session.execute.await_args.args[0] == ("/bin/rm", "-f", "--", str(archive))


@pytest.mark.anyio
async def test_require_active_step_and_matching_release():
    state = uploading()
    session = AsyncMock()
    with pytest.raises(InvalidDeploymentTransition):
        await ReleaseUpload(session).run(state.cancel())
    session.execute.assert_not_awaited()
    with pytest.raises(InvalidDeploymentTransition):
        state.complete_step(DeploymentStep.UPLOAD)
    wrong = Release(version="unrelated", sha256="d" * 64, file_count=1, size_bytes=1)
    with pytest.raises(InvalidDeploymentTransition):
        state.complete_upload(wrong)
    with pytest.raises(ValueError):
        publish_command(PurePosixPath("/opt/logwarden/.env"), wrong)
    for release in (None, wrong):
        with pytest.raises(ValidationError):
            DeploymentState.model_validate(state.model_dump() | {"step": "start_services", "release": release})


@pytest.mark.skipif(sys.platform != "linux", reason="Requires native Linux filesystem permissions and GNU tar")
def test_linux_release_publication_and_recovery(tmp_path):
    root = tmp_path.resolve() / "team's $HOME"
    state = uploading(install_dir=str(root))
    bundle = build_bundle(VERSION)
    archive = root / (".logwarden-" + "0" * 32 + ".tar.gz")
    release = root / bundle.release.directory

    def publish(payload):
        archive.write_bytes(payload)
        archive.chmod(0o600)
        result = subprocess.run(publish_command(archive, bundle.release), capture_output=True, timeout=15)
        assert not archive.exists() and not list(root.glob("releases/.incoming.*"))
        return result

    subprocess.run(configuration_command(state.diagnostics), check=True, capture_output=True, timeout=10)
    env = root / ".env"
    original = env.read_bytes()
    assert publish(b"truncated").returncode == 22 and not release.exists()
    assert publish(bundle.content).stdout == b"verified\n"
    main = release / "logwarden/main.py"
    assert main.read_bytes() == (SOURCE_ROOT / "logwarden/main.py").read_bytes()
    assert main.stat().st_mode & 0o777 == 0o644
    assert publish(bundle.content).stdout == b"verified\n"
    main.write_bytes(b"changed")
    assert publish(bundle.content).returncode == 23 and main.read_bytes() == b"changed"
    assert env.read_bytes() == original and not (release / ".env").exists()
    env.unlink()
    assert subprocess.run(configuration_command(state.diagnostics), capture_output=True, timeout=10).returncode == 20
    assert not env.exists()
