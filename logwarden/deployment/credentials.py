import asyncio
import hashlib
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import SecretStr

from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.schemas import ServerTarget
from logwarden.deployment.state import FailureCode

if TYPE_CHECKING:
    from keyring.backend import KeyringBackend


def _native_keyring() -> "KeyringBackend":
    if sys.platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring
        return WinVaultKeyring()
    if sys.platform == "darwin":
        from keyring.backends.macOS import Keyring
        return Keyring()
    if sys.platform == "linux":
        from keyring.backends.SecretService import Keyring
        return Keyring()
    raise SSHError(FailureCode.CREDENTIAL_STORE)


class PassphraseStore:
    @staticmethod
    def _account(server: ServerTarget, private_key: Path) -> str:
        path = os.path.normcase(os.path.abspath(private_key))
        identity = "\0".join((server.host, str(server.port), server.username, path))
        return hashlib.sha256(identity.encode("utf-8")).hexdigest()

    @staticmethod
    def _read(account: str) -> SecretStr | None:
        try:
            value = _native_keyring().get_password(f"LogWarden SSH/{account}", "passphrase")
            return SecretStr(value) if value is not None else None
        except Exception:
            raise SSHError(FailureCode.CREDENTIAL_STORE) from None

    @staticmethod
    def _write(account: str, passphrase: SecretStr | None) -> None:
        try:
            backend = _native_keyring()
            service = f"LogWarden SSH/{account}"
            if passphrase is None:
                backend.delete_password(service, "passphrase")
            else:
                backend.set_password(service, "passphrase", passphrase.get_secret_value())
        except Exception:
            raise SSHError(FailureCode.CREDENTIAL_STORE) from None

    async def load(self, server: ServerTarget, private_key: Path) -> SecretStr | None:
        return await asyncio.to_thread(self._read, self._account(server, private_key))

    async def save(self, server: ServerTarget, private_key: Path, passphrase: SecretStr) -> None:
        await asyncio.to_thread(self._write, self._account(server, private_key), passphrase)

    async def forget(self, server: ServerTarget, private_key: Path) -> None:
        await asyncio.to_thread(self._write, self._account(server, private_key), None)
