import asyncio
import hashlib
import math
import os
import shlex
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from uuid import uuid4

import asyncssh
from pydantic import SecretStr

from logwarden.deployment.contracts import CommandResult
from logwarden.deployment.credentials import PassphraseStore
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.schemas import ServerTarget
from logwarden.deployment.state import FailureCode
from logwarden.deployment.trust import ConfirmHost, HostIdentity, TrustedHosts


def _check_timeout(timeout: float) -> None:
    if isinstance(timeout, bool) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Timeout must be finite and positive")


@contextmanager
def _translate_errors(default: FailureCode) -> Iterator[None]:
    try:
        yield
    except TimeoutError:
        raise SSHError(FailureCode.TIMEOUT) from None
    except asyncssh.HostKeyNotVerifiable:
        raise SSHError(FailureCode.HOST_KEY) from None
    except asyncssh.PermissionDenied:
        raise SSHError(FailureCode.AUTHENTICATION) from None
    except asyncssh.SFTPPermissionDenied:
        raise SSHError(FailureCode.PERMISSION_DENIED) from None
    except (asyncssh.ConnectionLost, asyncssh.SFTPConnectionLost, ConnectionError):
        raise SSHError(FailureCode.CONNECTION) from None
    except (asyncssh.Error, OSError):
        raise SSHError(default) from None


@dataclass(frozen=True, slots=True, kw_only=True)
class AsyncSSHConnector:
    private_key: Path = field(repr=False)
    known_hosts: Path | TrustedHosts = field(default_factory=lambda: Path.home() / ".ssh" / "known_hosts")
    passphrase: SecretStr | None = field(default=None, repr=False)
    confirm_host: ConfirmHost | None = field(default=None, repr=False)
    passphrases: PassphraseStore | None = field(default=None, repr=False)
    remember_passphrase: bool = False
    connect_timeout: float = 15
    upload_timeout: float = 60

    def __post_init__(self) -> None:
        _check_timeout(self.connect_timeout)
        _check_timeout(self.upload_timeout)

        if self.confirm_host is not None and not isinstance(self.known_hosts, TrustedHosts):
            raise ValueError("Host confirmation requires a LogWarden trust store")
        if type(self.remember_passphrase) is not bool:
            raise ValueError("Remember passphrase must be a boolean")
        if self.remember_passphrase and (self.passphrases is None or self.passphrase is None):
            raise ValueError("Saving requires both a passphrase and a credential store")

    async def _trusted_keys(
        self, server: ServerTarget,
    ) -> asyncssh.SSHKnownHosts | tuple[list[asyncssh.SSHKey], list, list]:
        if isinstance(self.known_hosts, TrustedHosts):
            async with asyncio.timeout(self.connect_timeout):
                key = await asyncssh.get_server_host_key(server.host, server.port, config=None)
            if key is None:
                raise SSHError(FailureCode.HOST_KEY)
            await self.known_hosts.verify(HostIdentity.from_key(server, key), self.confirm_host)
            return ([key], [], [])
        try:
            return await asyncio.to_thread(asyncssh.read_known_hosts, str(self.known_hosts))
        except (OSError, ValueError):
            raise SSHError(FailureCode.HOST_KEY) from None

    async def _private_key(self, server: ServerTarget) -> asyncssh.SSHKey:
        passphrase = self.passphrase
        if passphrase is None and self.passphrases is not None:
            passphrase = await self.passphrases.load(server, self.private_key)
        try:
            phrase = passphrase.get_secret_value() if passphrase is not None else None
            return await asyncio.to_thread(asyncssh.read_private_key, self.private_key, phrase)
        except (OSError, ValueError, asyncssh.KeyEncryptionError):
            raise SSHError(FailureCode.AUTHENTICATION) from None

    @asynccontextmanager
    async def connect(self, server: ServerTarget) -> AsyncIterator["AsyncSSHSession"]:
        with _translate_errors(FailureCode.CONNECTION):
            hosts = await self._trusted_keys(server)
            async with asyncio.timeout(self.connect_timeout):
                key = await self._private_key(server)
                connection = await asyncssh.connect(
                    server.host, port=server.port, username=server.username,
                    known_hosts=hosts, client_keys=[key], config=None, agent_path=None,
                    preferred_auth="publickey", password_auth=False, kbdint_auth=False,
                    keepalive_interval=30, keepalive_count_max=3,
                )
        try:
            if self.remember_passphrase and self.passphrases is not None and self.passphrase is not None:
                await self.passphrases.save(server, self.private_key, self.passphrase)
            yield AsyncSSHSession(connection, self.upload_timeout)
        finally:
            connection.close()
            await connection.wait_closed()


class AsyncSSHSession:
    def __init__(self, connection: asyncssh.SSHClientConnection, upload_timeout: float):
        self._connection = connection
        self._upload_timeout = upload_timeout

    def is_closed(self) -> bool:
        return self._connection.is_closed()

    async def wait_closed(self) -> None:
        await self._connection.wait_closed()

    @asynccontextmanager
    async def forward_api(self, api_port: int) -> AsyncIterator[int]:
        if type(api_port) is not int or not 1 <= api_port <= 65535:
            raise ValueError("Invalid API port")
        with _translate_errors(FailureCode.TUNNEL_FAILED):
            async with asyncio.timeout(10):
                listener = await self._connection.forward_local_port("127.0.0.1", 0, "127.0.0.1", api_port)
        try:
            if self._connection.is_closed():
                raise SSHError(FailureCode.CONNECTION)
            yield listener.get_port()
        finally:
            listener.close()
            with suppress(TimeoutError):
                async with asyncio.timeout(2):
                    await listener.wait_closed()

    async def execute(
        self, argv: tuple[str, ...], *, timeout: float, stdin: SecretStr | None = None,
    ) -> CommandResult:
        if stdin is not None and not isinstance(stdin, SecretStr):
            raise TypeError("Standard input must be wrapped in SecretStr")
        _check_timeout(timeout)
        if not isinstance(argv, tuple) or not argv or not argv[0] or any(
            not isinstance(arg, str) or "\x00" in arg for arg in argv
        ):
            raise ValueError("Expected a non-empty argument vector without NUL bytes")
        with _translate_errors(FailureCode.COMMAND_FAILED):
            async with asyncio.timeout(timeout):
                process = await self._connection.create_process(shlex.join(argv), encoding="utf-8", errors="replace")
                try:
                    if stdin is not None:
                        process.stdin.write(stdin.get_secret_value())
                        await process.stdin.drain()
                    process.stdin.write_eof()
                    result = await process.wait()
                finally:
                    process.close()
        if result.exit_status is None:
            raise SSHError(FailureCode.COMMAND_FAILED)
        return CommandResult(exit_code=result.exit_status, stdout=result.stdout, stderr=result.stderr)

    async def download(self, source: PurePosixPath, destination: Path, *, size: int, sha256: str) -> None:
        if source.anchor != "/" or ".." in source.parts or not source.name or size <= 0:
            raise ValueError("Invalid backup file")
        if destination.exists() or destination.is_symlink():
            raise FileExistsError
        with _translate_errors(FailureCode.TRANSFER_FAILED):
            async with asyncio.timeout(1800), self._connection.start_sftp_client() as sftp:
                with NamedTemporaryFile(dir=destination.parent, delete_on_close=False) as local:
                    digest = hashlib.sha256()
                    async with await sftp.open(source, "rb") as remote:
                        while chunk := await remote.read(256 * 1024):
                            if local.tell() + len(chunk) > size:
                                raise SSHError(FailureCode.CHECKSUM_MISMATCH)
                            digest.update(chunk)
                            await asyncio.to_thread(local.write, chunk)
                    if local.tell() != size or digest.hexdigest() != sha256:
                        raise SSHError(FailureCode.CHECKSUM_MISMATCH)
                    local.close()
                    os.link(local.name, destination)

    async def upload(self, content: bytes, destination: PurePosixPath, *, mode: int = 0o600) -> None:
        if not isinstance(destination, PurePosixPath) or destination.anchor != "/" or not destination.name:
            raise ValueError("Expected an absolute Linux file path")
        if ".." in destination.parts or not str(destination).isprintable() or "\\" in str(destination):
            raise ValueError("Invalid remote file path")
        if type(mode) is not int or not 0 <= mode <= 0o777:
            raise ValueError("Expected Unix permission bits")
        with _translate_errors(FailureCode.TRANSFER_FAILED):
            async with asyncio.timeout(self._upload_timeout):
                async with self._connection.start_sftp_client() as sftp:
                    temporary = destination.with_name(f".logwarden-{uuid4().hex}.tmp")
                    attrs = asyncssh.SFTPAttrs(permissions=0o600)
                    remote = await sftp.open(temporary, "xb", attrs)
                    try:
                        async with remote:
                            await remote.write(content)
                            await remote.chmod(mode)
                        await sftp.posix_rename(temporary, destination)
                    except BaseException:
                        with suppress(asyncssh.Error, OSError):
                            async with asyncio.timeout(3):
                                await sftp.remove(temporary)
                        raise
