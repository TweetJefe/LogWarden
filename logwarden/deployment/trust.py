import asyncio
import sqlite3
from collections.abc import Awaitable, Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import asyncssh

from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.schemas import ServerTarget
from logwarden.deployment.state import FailureCode


@dataclass(frozen=True, slots=True)
class HostIdentity:
    host: str
    port: int
    algorithm: str
    fingerprint: str

    @classmethod
    def from_key(cls, server: ServerTarget, key: asyncssh.SSHKey) -> "HostIdentity":
        return cls(server.host, server.port, key.get_algorithm(), key.get_fingerprint("sha256"))


ConfirmHost = Callable[[HostIdentity], Awaitable[bool]]


class HostKeyChanged(SSHError):
    def __init__(self, expected: HostIdentity, received: HostIdentity):
        self.expected = expected
        self.received = received
        super().__init__(FailureCode.HOST_KEY_CHANGED)


@dataclass(frozen=True, slots=True)
class TrustedHosts:
    path: Path = field(default_factory=lambda: Path.home() / ".logwarden" / "ssh-hosts.sqlite3")

    @contextmanager
    def _database(self) -> Iterator[sqlite3.Connection]:
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path, autocommit=True)) as db:
                db.execute("""
                    CREATE TABLE IF NOT EXISTS trusted_hosts (
                        host TEXT NOT NULL, port INTEGER NOT NULL,
                        algorithm TEXT NOT NULL, fingerprint TEXT NOT NULL,
                        PRIMARY KEY (host, port)
                    )
                """)
                yield db
        except (OSError, sqlite3.Error):
            raise SSHError(FailureCode.HOST_KEY) from None

    def entries(self) -> list[HostIdentity]:
        with self._database() as db:
            rows = db.execute("SELECT host, port, algorithm, fingerprint FROM trusted_hosts ORDER BY host, port")
            return [HostIdentity(*row) for row in rows]

    def forget(self, identity: HostIdentity) -> bool:
        with self._database() as db:
            deleted = db.execute(
                "DELETE FROM trusted_hosts WHERE host=? AND port=? AND algorithm=? AND fingerprint=?",
                (identity.host, identity.port, identity.algorithm, identity.fingerprint),
            )
            return deleted.rowcount == 1

    def _matches(self, identity: HostIdentity, *, remember: bool = False) -> bool:
        with self._database() as db:
            if remember:
                db.execute(
                    "INSERT INTO trusted_hosts(host, port, algorithm, fingerprint) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(host, port) DO NOTHING",
                    (identity.host, identity.port, identity.algorithm, identity.fingerprint),
                )
            row = db.execute(
                "SELECT host, port, algorithm, fingerprint FROM trusted_hosts WHERE host=? AND port=?",
                (identity.host, identity.port),
            ).fetchone()
        if row is None:
            return False
        expected = HostIdentity(*row)
        if expected != identity:
            raise HostKeyChanged(expected, identity)
        return True

    async def verify(self, identity: HostIdentity, confirm: ConfirmHost | None) -> None:
        if await asyncio.to_thread(self._matches, identity):
            return
        if confirm is None or await confirm(identity) is not True:
            raise SSHError(FailureCode.HOST_KEY)
        if not await asyncio.to_thread(self._matches, identity, remember=True):
            raise SSHError(FailureCode.HOST_KEY)
