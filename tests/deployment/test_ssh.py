import asyncio
import shlex
from dataclasses import replace
from pathlib import PurePosixPath
from types import SimpleNamespace

import asyncssh
import pytest
from pydantic import SecretStr

from logwarden.deployment.contracts import CommandResult, RemoteConnector
from logwarden.deployment.schemas import ServerTarget
from logwarden.deployment.ssh import AsyncSSHConnector, SSHError
from logwarden.deployment.state import FailureCode

pytestmark = pytest.mark.anyio


@pytest.fixture
async def server(tmp_path):
    host_key = asyncssh.generate_private_key("ssh-ed25519")
    user_key = asyncssh.generate_private_key("ssh-ed25519")
    identity = tmp_path / "identity"
    identity.write_bytes(user_key.export_private_key("pkcs8-pem", passphrase="fixture-passphrase"))
    root = tmp_path / "files"
    root.mkdir()
    connections = set()
    commands = []
    opened = []
    permissions = []
    started = asyncio.Event()
    closed = asyncio.Event()

    class Server(asyncssh.SSHServer):
        def connection_made(self, conn):
            self.connection = conn
            connections.add(conn)

        def connection_lost(self, exc):
            connections.discard(self.connection)
            closed.set()

        def public_key_auth_supported(self):
            return True

        def validate_public_key(self, username, key):
            return username == "deploy" and key == user_key.convert_to_public()

    class Files(asyncssh.SFTPServer):
        def __init__(self, channel):
            super().__init__(channel, chroot=str(root))

        def open(self, path, pflags, attrs):
            opened.append((path, attrs.permissions))
            return super().open(path, pflags, attrs)

        def fsetstat(self, file_obj, attrs):
            permissions.append(attrs.permissions)
            return super().fsetstat(file_obj, attrs)

        def posix_rename(self, oldpath, newpath):
            if newpath == b"/protected":
                raise asyncssh.SFTPPermissionDenied("sensitive server output")
            return super().posix_rename(oldpath, newpath)

    async def command(process):
        commands.append(process.command)
        if process.command == "wait":
            started.set()
            await process.wait_closed()
            return
        process.stdout.write("sample output")
        process.stderr.write("sample error")
        process.exit(7)

    async with asyncssh.listen(
        "127.0.0.1", 0, config=None, server_factory=Server, server_host_keys=[host_key],
        process_factory=command, sftp_factory=Files,
    ) as listener:
        target = ServerTarget(host="127.0.0.1", port=listener.get_port(), username="deploy")
        hosts = tmp_path / "known_hosts"
        hosts.write_bytes(f"[{target.host}]:{target.port} ".encode() + host_key.export_public_key())
        connector = AsyncSSHConnector(
            private_key=identity, known_hosts=hosts, passphrase=SecretStr("fixture-passphrase"),
        )
        try:
            yield SimpleNamespace(
                connector=connector, target=target, root=root, commands=commands, opened=opened,
                started=started, closed=closed, permissions=permissions,
            )
        finally:
            for connection in tuple(connections):
                connection.abort()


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
