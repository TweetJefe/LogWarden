import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

import asyncssh
import pytest
from pydantic import SecretStr

from logwarden.deployment.credentials import PassphraseStore
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.state import FailureCode
from logwarden.deployment.trust import HostIdentity, HostKeyChanged, TrustedHosts

pytestmark = pytest.mark.anyio


@pytest.fixture
def trust(tmp_path):
    return TrustedHosts(tmp_path / "logwarden" / "hosts.sqlite3")


@pytest.fixture
def vault(monkeypatch):
    entries = {}
    backend = Mock()
    backend.get_password.side_effect = lambda service, account: entries.get((service, account))
    backend.set_password.side_effect = lambda service, account, value: entries.update({(service, account): value})
    backend.delete_password.side_effect = lambda service, account: entries.pop((service, account))
    monkeypatch.setattr("logwarden.deployment.credentials._native_keyring", lambda: backend)
    return backend


async def test_first_connection_pins_key_and_next_login_uses_saved_identity(server, trust):
    confirm = AsyncMock(return_value=True)
    connector = replace(server.connector, known_hosts=trust, confirm_host=confirm)
    async with connector.connect(server.target) as session:
        assert (await session.execute(("inspect",), timeout=5)).exit_code == 7
    expected = HostIdentity(server.target.host, server.target.port, "ssh-ed25519", server.host_key.get_fingerprint())
    confirm.assert_awaited_once_with(expected)
    assert expected.fingerprint.startswith("SHA256:")
    reopened = TrustedHosts(trust.path)
    assert reopened.entries() == [expected]
    async with replace(connector, known_hosts=reopened, confirm_host=None).connect(server.target):
        pass
    assert reopened.forget(expected)
    assert not reopened.entries()
    with pytest.raises(SSHError) as error:
        async with replace(connector, confirm_host=None).connect(server.target):
            pytest.fail("A forgotten server needs approval")
    assert error.value.code == FailureCode.HOST_KEY
    assert not trust.entries()


async def test_reject_unknown_server_before_loading_credentials(server, trust, vault):
    confirm = AsyncMock(return_value=False)
    connector = replace(
        server.connector, known_hosts=trust, confirm_host=confirm, passphrase=None, passphrases=PassphraseStore(),
    )
    with pytest.raises(SSHError) as error:
        async with connector.connect(server.target):
            pytest.fail("Rejected server was allowed")
    assert error.value.code == FailureCode.HOST_KEY
    confirm.assert_awaited_once()
    vault.get_password.assert_not_called()
    assert not trust.entries()


async def test_changed_key_requires_explicit_removal_before_new_approval(server, trust):
    old_key = asyncssh.generate_private_key("ssh-ed25519")
    old = HostIdentity.from_key(server.target, old_key)
    await trust.verify(old, AsyncMock(return_value=True))
    confirm = AsyncMock(return_value=True)
    connector = replace(server.connector, known_hosts=trust, confirm_host=confirm)
    with pytest.raises(HostKeyChanged) as error:
        async with connector.connect(server.target):
            pytest.fail("Changed server key was accepted")
    assert error.value.code == FailureCode.HOST_KEY_CHANGED
    assert error.value.expected == old
    assert error.value.received == HostIdentity.from_key(server.target, server.host_key)
    confirm.assert_not_awaited()
    assert trust.entries() == [old]
    assert trust.forget(old)
    async with connector.connect(server.target):
        pass
    confirm.assert_awaited_once_with(error.value.received)
    assert not trust.forget(old)
    assert trust.entries() == [error.value.received]


async def test_authenticated_connection_must_present_the_reviewed_key(server, trust, monkeypatch):
    other_key = asyncssh.generate_private_key("ssh-ed25519").convert_to_public()
    monkeypatch.setattr(asyncssh, "get_server_host_key", AsyncMock(return_value=other_key))
    connector = replace(server.connector, known_hosts=trust, confirm_host=AsyncMock(return_value=True))
    with pytest.raises(SSHError) as error:
        async with connector.connect(server.target):
            pytest.fail("A different key was presented during login")
    assert error.value.code == FailureCode.HOST_KEY
    assert not server.commands


async def test_concurrent_confirmation_cannot_overwrite_another_key(trust):
    first = HostIdentity("node", 22, "ssh-ed25519", "SHA256:first")
    second = replace(first, fingerprint="SHA256:second")

    async def accept_after_another_decision(identity):
        await trust.verify(second, AsyncMock(return_value=True))
        return True

    with pytest.raises(HostKeyChanged):
        await trust.verify(first, accept_after_another_decision)
    other_port = replace(first, port=2200)
    await trust.verify(other_port, AsyncMock(return_value=True))
    assert trust.entries() == [second, other_port]


async def test_unreadable_trust_database_fails_closed(trust):
    trust.path.parent.mkdir()
    trust.path.write_bytes(b"not a database")
    confirm = AsyncMock(return_value=True)
    with pytest.raises(SSHError) as error:
        await trust.verify(HostIdentity("node", 22, "ssh-ed25519", "SHA256:sample"), confirm)
    assert error.value.code == FailureCode.HOST_KEY
    confirm.assert_not_awaited()


async def test_passphrase_remembered_only_after_login_and_can_be_forgotten(server, vault):
    store = PassphraseStore()
    connector = replace(server.connector, passphrases=store)
    async with connector.connect(server.target):
        pass
    vault.set_password.assert_not_called()
    rejected = replace(connector, remember_passphrase=True, passphrase=SecretStr("wrong"))
    with pytest.raises(SSHError) as error:
        async with rejected.connect(server.target):
            pytest.fail("Wrong passphrase accepted")
    assert error.value.code == FailureCode.AUTHENTICATION
    vault.set_password.assert_not_called()
    remember = replace(connector, remember_passphrase=True)
    with pytest.raises(SSHError) as error:
        async with remember.connect(server.target.model_copy(update={"username": "other"})):
            pytest.fail("Rejected account accepted")
    assert error.value.code == FailureCode.AUTHENTICATION
    vault.set_password.assert_not_called()
    async with remember.connect(server.target):
        pass
    vault.set_password.assert_called_once()
    saved = replace(connector, passphrase=None)
    async with saved.connect(server.target):
        pass
    vault.get_password.assert_called_once()
    await store.forget(server.target, connector.private_key)
    assert await store.load(server.target, connector.private_key) is None


async def test_passphrases_scoped_to_server_user_port_and_identity(server, vault):
    store = PassphraseStore()
    target, key = server.target, server.connector.private_key
    await store.save(target, key, SecretStr("sample-secret"))
    assert (await store.load(target, key)).get_secret_value() == "sample-secret"
    for fields in ({"host": "other.example"}, {"username": "other"}, {"port": 22}):
        assert await store.load(target.model_copy(update=fields), key) is None
    assert await store.load(target, key.with_name("another-key")) is None


async def test_missing_vault_cannot_silently_store_or_read_credentials(server, monkeypatch):
    def unavailable():
        raise RuntimeError("keyring unavailable")

    monkeypatch.setattr("logwarden.deployment.credentials._native_keyring", unavailable)
    connector = replace(server.connector, passphrases=PassphraseStore(), passphrase=None)
    with pytest.raises(SSHError) as error:
        async with connector.connect(server.target):
            pytest.fail("Login requires the vault")
    assert error.value.code == FailureCode.CREDENTIAL_STORE
    with pytest.raises(ValueError):
        replace(server.connector, remember_passphrase=True)
    with pytest.raises(ValueError):
        replace(server.connector, passphrases=PassphraseStore(), remember_passphrase="false")


async def test_vault_failure_does_not_expose_secret_or_leave_connection_open(server, vault):
    vault.set_password.side_effect = RuntimeError("private-error-detail")
    connector = replace(server.connector, passphrases=PassphraseStore(), remember_passphrase=True)
    with pytest.raises(SSHError) as error:
        async with connector.connect(server.target):
            pytest.fail("Failed to save the credential")
    assert error.value.code == FailureCode.CREDENTIAL_STORE
    assert "private-error-detail" not in str(error.value)
    assert "fixture-passphrase" not in repr(connector)
    await asyncio.wait_for(server.closed.wait(), timeout=3)
