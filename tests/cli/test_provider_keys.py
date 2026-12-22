from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy.exc import SQLAlchemyError
from typer.testing import CliRunner

from logwarden import cli
from logwarden.providers.secrets import ProviderSecretError

TOKEN = "test-only-private-provider-key"


@pytest.fixture
def change(monkeypatch):
    action = AsyncMock()
    monkeypatch.setattr(cli, "_change_provider_key", action)
    return action


def test_set_key_uses_hidden_prompt(change):
    provider_id = uuid4()
    result = CliRunner().invoke(cli.app, ["set-provider-key", str(provider_id)], input=f"{TOKEN}\n{TOKEN}\n")
    assert result.exit_code == 0 and TOKEN not in result.output
    change.assert_awaited_once_with(provider_id, SecretStr(TOKEN))


def test_unconfirmed_key_is_not_saved(change):
    result = CliRunner().invoke(cli.app, ["set-provider-key", str(uuid4())], input=f"{TOKEN}\nother\n")
    assert result.exit_code != 0 and TOKEN not in result.output
    change.assert_not_awaited()


@pytest.mark.parametrize("error", [ProviderSecretError("Invalid PROVIDER_ENCRYPTION_KEY"), SQLAlchemyError(TOKEN)])
def test_failure_does_not_expose_input_or_database_parameters(change, error):
    change.side_effect = error
    result = CliRunner().invoke(cli.app, ["set-provider-key", str(uuid4())], input=f"{TOKEN}\n{TOKEN}\n")
    assert result.exit_code == 1 and TOKEN not in result.output


def test_clear_key_requires_confirmation(change):
    provider_id = uuid4()
    command = ["clear-provider-key", str(provider_id)]
    declined = CliRunner().invoke(cli.app, command, input="n\n")
    assert declined.exit_code != 0
    change.assert_not_awaited()
    accepted = CliRunner().invoke(cli.app, command, input="y\n")
    assert accepted.exit_code == 0
    change.assert_awaited_once_with(provider_id, None)
