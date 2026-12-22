import asyncio
from types import SimpleNamespace

import asyncssh
import pytest
from pydantic import SecretStr

from logwarden.deployment.schemas import ServerTarget
from logwarden.deployment.ssh import AsyncSSHConnector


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
    forwarding = SimpleNamespace(allowed=None, requests=[])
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

        def connection_requested(self, dest_host, dest_port, orig_host, orig_port):
            forwarding.requests.append((dest_host, dest_port, orig_host))
            return (dest_host, dest_port) == forwarding.allowed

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
        if process.command == "check-input":
            value = await process.stdin.read()
            process.exit(0 if value == "private stdin with spaces" else 1)
            return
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
                connector=connector, target=target, host_key=host_key.convert_to_public(), root=root,
                forwarding=forwarding, connections=connections,
                commands=commands, opened=opened, started=started, closed=closed, permissions=permissions,
            )
        finally:
            for connection in tuple(connections):
                connection.abort()


@pytest.fixture
async def api_server():
    api = SimpleNamespace(
        paths=[], headers=[], responses={"/health": (200, b'{"status":"ok"}'), "/ready": (200, b'{"status":"ready"}')},
        started=asyncio.Event(), paused=False,
    )

    async def respond(reader, writer):
        try:
            headers = await reader.readuntil(b"\r\n\r\n")
            for line in headers.splitlines():
                name, _, value = line.partition(b":")
                if name.lower() == b"content-length":
                    await reader.readexactly(int(value))
                    break
            path = headers.split(b" ")[1].decode()
            api.paths.append(path)
            api.headers.append(headers)
            api.started.set()
            if api.paused:
                await reader.read()
                return
            status, body = api.responses.get(path, (404, b""))
            writer.write(
                f"HTTP/1.1 {status} Status\r\nContent-Length: {len(body)}\r\n".encode()
                + b"Connection: close\r\nContent-Type: application/json\r\nLocation: /redirect\r\n\r\n" + body
            )
            await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    async with await asyncio.start_server(respond, "127.0.0.1", 0) as listener:
        api.port = listener.sockets[0].getsockname()[1]
        yield api
