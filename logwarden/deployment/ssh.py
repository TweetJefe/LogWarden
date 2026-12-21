import asyncio
import math
import shlex
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from uuid import uuid4

import asyncssh
from pydantic import SecretStr

from logwarden.deployment.contracts import CommandResult
from logwarden.deployment.schemas import ServerTarget
from logwarden.deployment.state import FailureCode


class SSHError(Exception):
    def __init__(self, code: FailureCode):
        self.code = code
        super().__init__(code.value)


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
    known_hosts: Path = field(default_factory=lambda: Path.home() / ".ssh" / "known_hosts")
    passphrase: SecretStr | None = field(default=None, repr=False)
    connect_timeout: float = 15
    upload_timeout: float = 60

    def __post_init__(self) -> None:
        _check_timeout(self.connect_timeout)
        _check_timeout(self.upload_timeout)

    def _load_keys(self) -> tuple[asyncssh.SSHKnownHosts, asyncssh.SSHKey]:
        try:
            hosts = asyncssh.read_known_hosts(str(self.known_hosts))
        except (OSError, ValueError):
            raise SSHError(FailureCode.HOST_KEY) from None
        try:
            phrase = self.passphrase.get_secret_value() if self.passphrase is not None else None
            key = asyncssh.read_private_key(self.private_key, phrase)
        except (OSError, ValueError, asyncssh.KeyEncryptionError):
            raise SSHError(FailureCode.AUTHENTICATION) from None
        return hosts, key

    @asynccontextmanager
    async def connect(self, server: ServerTarget) -> AsyncIterator["AsyncSSHSession"]:
        with _translate_errors(FailureCode.CONNECTION):
            async with asyncio.timeout(self.connect_timeout):
                hosts, key = await asyncio.to_thread(self._load_keys)
                connection = await asyncssh.connect(
                    server.host, port=server.port, username=server.username,
                    known_hosts=hosts, client_keys=[key], config=None, agent_path=None,
                    preferred_auth="publickey", password_auth=False, kbdint_auth=False,
                )
        try:
            yield AsyncSSHSession(connection, self.upload_timeout)
        finally:
            connection.close()
            await connection.wait_closed()


class AsyncSSHSession:
    def __init__(self, connection: asyncssh.SSHClientConnection, upload_timeout: float):
        self._connection = connection
        self._upload_timeout = upload_timeout

    async def execute(self, argv: tuple[str, ...], *, timeout: float) -> CommandResult:
        _check_timeout(timeout)
        if not isinstance(argv, tuple) or not argv or not argv[0] or any(
            not isinstance(arg, str) or "\x00" in arg for arg in argv
        ):
            raise ValueError("Expected a non-empty argument vector without NUL bytes")
        with _translate_errors(FailureCode.COMMAND_FAILED):
            async with asyncio.timeout(timeout):
                process = await self._connection.create_process(shlex.join(argv), encoding="utf-8", errors="replace")
                try:
                    process.stdin.write_eof()
                    result = await process.wait()
                finally:
                    process.close()
        if result.exit_status is None:
            raise SSHError(FailureCode.COMMAND_FAILED)
        return CommandResult(exit_code=result.exit_status, stdout=result.stdout, stderr=result.stderr)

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
