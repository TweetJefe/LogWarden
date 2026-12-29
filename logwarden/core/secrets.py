import base64
import os
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import SecretStr

VERSION = b"\x01"
NONCE_SIZE = 12


class SecretStorageError(Exception):
    pass


def _cipher(master_key: SecretStr | None) -> AESGCM:
    if not master_key:
        raise SecretStorageError("Set PROVIDER_ENCRYPTION_KEY to use stored credentials")
    try:
        key = base64.b64decode(master_key.get_secret_value(), altchars=b"-_", validate=True)
    except ValueError:
        raise SecretStorageError("Invalid PROVIDER_ENCRYPTION_KEY") from None
    if len(key) != 32:
        raise SecretStorageError("Invalid PROVIDER_ENCRYPTION_KEY")
    return AESGCM(key)


def secret_context(purpose: bytes, connection_id: UUID, provider_type: str, base_url: str) -> bytes:
    return b"\x00".join((purpose, VERSION, connection_id.bytes, provider_type.encode(), base_url.encode()))


def encrypt_secret(master_key: SecretStr | None, secret: SecretStr, context: bytes) -> bytes:
    nonce = os.urandom(NONCE_SIZE)
    payload = _cipher(master_key).encrypt(nonce, secret.get_secret_value().encode("ascii"), context)
    return VERSION + nonce + payload


def decrypt_secret(master_key: SecretStr | None, encrypted: bytes, context: bytes) -> SecretStr:
    if not encrypted.startswith(VERSION) or not 30 <= len(encrypted) <= 4125:
        raise SecretStorageError("Invalid stored credential")
    nonce = encrypted[1:1 + NONCE_SIZE]
    payload = encrypted[1 + NONCE_SIZE:]
    try:
        value = _cipher(master_key).decrypt(nonce, payload, context)
        return SecretStr(value.decode("ascii"))
    except (InvalidTag, UnicodeDecodeError):
        raise SecretStorageError("Cannot decrypt stored credential") from None
