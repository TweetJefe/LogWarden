import asyncio
import hashlib
import shlex
from dataclasses import replace
from pathlib import PurePosixPath

import asyncssh
import pytest
from pydantic import SecretStr

from logwarden.deployment.contracts import CommandResult, RemoteConnector
from logwarden.deployment.schemas import ServerTarget
from logwarden.deployment.ssh import SSHError
from logwarden.deployment.state import FailureCode

pytestmark = pytest.mark.anyio


async def test_key_login_and_command_arguments(server):
    connector: RemoteConnector = server.connector
    argv = ("inspect", "path with spaces", "it's quoted", "", "a;b", "$HOME", "two\nlines")
    async with connector.connect(server.target) as session:
        result = await session.execute(argv, timeout=5)
        assert result == CommandResult(7, "sample output", "sample error")
        assert shlex.split(server.commands[0]) == list(argv)
        assert "fixture-passphrase" not in repr(connector)
    await asyncio.wait_for(server.closed.wait(), timeout=3)


async def test_openssh_encrypted_identity(server):
    connector = server.connector
    key = asyncssh.read_private_key(connector.private_key, connector.passphrase.get_secret_value())
    connector.private_key.write_bytes(key.export_private_key("openssh", passphrase="new-passphrase"))
    encrypted = replace(connector, passphrase=SecretStr("new-passphrase"))
    async with encrypted.connect(server.target) as session:
        result = await session.execute(("inspect",), timeout=5)
        assert result.stdout == "sample output"


async def test_timeout_and_cancellation_leave_session_usable(server):
    async with server.connector.connect(server.target) as session:
        with pytest.raises(SSHError) as error:
            await session.execute(("wait",), timeout=0.2)
        assert error.value.code == FailureCode.TIMEOUT
        server.started.clear()
        task = asyncio.create_task(session.execute(("wait",), timeout=5))
        await asyncio.wait_for(server.started.wait(), timeout=3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert (await session.execute(("inspect",), timeout=5)).exit_code == 7


async def test_sftp_replaces_file_after_binary_upload(server):
    target = server.root / "env file"
    target.write_bytes(b"old")
    content = bytes(range(256)) * 1024
    async with server.connector.connect(server.target) as session:
        await session.upload(content, PurePosixPath("/env file"))
        assert target.read_bytes() == content
        await session.upload(b"", PurePosixPath("/env file"), mode=0o640)
        assert target.read_bytes() == b""
    assert list(server.root.iterdir()) == [target]
    assert len(server.opened) == 2
    assert server.permissions == [0o600, 0o640]
    assert all(path != b"/env file" and mode == 0o600 for path, mode in server.opened)


async def test_missing_remote_directory_is_a_transfer_failure(server):
    async with server.connector.connect(server.target) as session:
        with pytest.raises(SSHError) as error:
            await session.upload(b"secret", PurePosixPath("/missing/config"))
    assert error.value.code == FailureCode.TRANSFER_FAILED
    assert not list(server.root.iterdir())


async def test_failed_rename_preserves_destination_and_removes_temporary_file(server):
    target = server.root / "protected"
    target.write_bytes(b"previous")
    async with server.connector.connect(server.target) as session:
        with pytest.raises(SSHError) as error:
            await session.upload(b"new", PurePosixPath("/protected"))
    assert error.value.code == FailureCode.PERMISSION_DENIED
    assert "sensitive" not in str(error.value)
    assert list(server.root.iterdir()) == [target]
    assert target.read_bytes() == b"previous"


@pytest.mark.parametrize("trust", ["missing", "unknown", "changed"])
async def test_refuse_untrusted_host(server, trust):
    hosts = server.connector.known_hosts
    if trust == "missing":
        hosts.unlink()
    elif trust == "unknown":
        hosts.write_bytes(b"")
    else:
        prefix = hosts.read_bytes().split(b" ", 1)[0]
        hosts.write_bytes(prefix + b" " + asyncssh.generate_private_key("ssh-ed25519").export_public_key())
    with pytest.raises(SSHError) as error:
        async with server.connector.connect(server.target):
            pytest.fail("Untrusted SSH server accepted")
    assert error.value.code == FailureCode.HOST_KEY
    assert not server.commands


async def test_invalid_key_passphrase_and_rejected_user(server):
    other = ServerTarget(host=server.target.host, port=server.target.port, username="other")
    wrong = replace(server.connector, passphrase=SecretStr("wrong-secret"))
    for connector, target in ((wrong, server.target), (server.connector, other)):
        with pytest.raises(SSHError) as error:
            async with connector.connect(target):
                pytest.fail("Unexpected SSH login")
        assert error.value.code == FailureCode.AUTHENTICATION
        assert "wrong-secret" not in str(error.value)
    assert not server.commands


async def test_handshake_timeout(server, monkeypatch):
    async def stalled(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(asyncssh, "connect", stalled)
    connector = replace(server.connector, connect_timeout=0.25)
    with pytest.raises(SSHError) as error:
        async with connector.connect(server.target):
            pytest.fail("Handshake did not complete")
    assert error.value.code == FailureCode.TIMEOUT


async def test_validate_before_sending(server):
    async with server.connector.connect(server.target) as session:
        for argv in ((), ("",), ("ls", "value\0"), "ls"):
            with pytest.raises(ValueError):
                await session.execute(argv, timeout=1)
        for seconds in (0, -1, float("inf"), float("nan"), True):
            with pytest.raises(ValueError):
                await session.execute(("inspect",), timeout=seconds)
        for path in ("relative", "/", "/tmp/../other", "//host/file", "/tmp/bad\nname"):
            with pytest.raises(ValueError):
                await session.upload(b"test", PurePosixPath(path))
        with pytest.raises(ValueError):
            await session.upload(b"test", PurePosixPath("/file"), mode=0o4777)
    assert not server.commands and not server.opened


async def test_session_closes_without_reclassifying_caller_errors(server):
    with pytest.raises(OSError, match="caller"):
        async with server.connector.connect(server.target):
            raise OSError("caller")
    await asyncio.wait_for(server.closed.wait(), timeout=3)


async def test_private_input_is_sent_over_stdin_with_eof(server):
    secret = SecretStr("private stdin with spaces")
    async with server.connector.connect(server.target) as session:
        with pytest.raises(TypeError):
            await session.execute(("check-input",), timeout=5, stdin=secret.get_secret_value())
        result = await session.execute(("check-input",), timeout=5, stdin=secret)
    assert result == CommandResult(0, "", "")
    assert server.commands == ["check-input"]


async def test_download_verifies_stream_and_never_overwrites(server, tmp_path):
    content = bytes(range(256)) * 2049
    digest = hashlib.sha256(content).hexdigest()
    source = PurePosixPath("/snapshot.dump")
    (server.root / source.name).write_bytes(content)
    folder = tmp_path / "downloads"
    folder.mkdir()
    target = folder / "result.dump"
    async with server.connector.connect(server.target) as session:
        for size, checksum in ((len(content) - 1, digest), (len(content) + 1, digest), (len(content), "0" * 64)):
            with pytest.raises(SSHError) as error:
                await session.download(source, target, size=size, sha256=checksum)
            assert error.value.code == FailureCode.CHECKSUM_MISMATCH
            assert not list(folder.iterdir())
        await session.download(source, target, size=len(content), sha256=digest)
        assert target.read_bytes() == content and list(folder.iterdir()) == [target]
        target.write_bytes(b"existing")
        with pytest.raises(FileExistsError):
            await session.download(source, target, size=len(content), sha256=digest)
        assert target.read_bytes() == b"existing"
