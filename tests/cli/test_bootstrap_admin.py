import json
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.exc import SQLAlchemyError
from typer.testing import CliRunner

from logwarden import cli
from logwarden.users.enums import AdminBootstrapStatus

PASSWORD = "Test password $'\\\n\u0416"
PAYLOAD = json.dumps({"username": "first_admin", "password": PASSWORD})


@pytest.fixture
def bootstrap(monkeypatch):
    action = AsyncMock(return_value=AdminBootstrapStatus.CREATED)
    monkeypatch.setattr(cli, "_bootstrap_admin", action)
    return action


def test_bootstrap_reads_only_stdin_and_never_echoes_credentials(bootstrap):
    result = CliRunner().invoke(cli.app, ["bootstrap-admin"], input=PAYLOAD)
    assert result.exit_code == 0 and result.output == "created\n"
    data = bootstrap.await_args.args[0]
    assert data.username == "first_admin" and data.password.get_secret_value() == PASSWORD
    assert PASSWORD not in repr(bootstrap.await_args)


@pytest.mark.parametrize("status", ["existing", "required", "blocked"])
def test_check_mode_does_not_read_or_create(bootstrap, status):
    bootstrap.return_value = AdminBootstrapStatus(status)
    result = CliRunner().invoke(cli.app, ["bootstrap-admin", "--check"], input=PAYLOAD)
    assert result.exit_code == 0 and result.output == status + "\n"
    bootstrap.assert_awaited_once_with(None)


@pytest.mark.parametrize("payload", [
    "", "private-value", " " * 4097 + PAYLOAD, PAYLOAD + PAYLOAD,
    json.dumps({"username": "first_admin", "password": "short"}),
    json.dumps({"username": "Invalid", "password": PASSWORD}),
    json.dumps({"username": "first_admin", "password": PASSWORD, "role": "admin"}),
])
def test_reject_invalid_json_and_credentials(bootstrap, payload):
    result = CliRunner().invoke(cli.app, ["bootstrap-admin"], input=payload)
    assert result.exit_code == 2 and result.output == "Invalid administrator input.\n"
    bootstrap.assert_not_awaited()


def test_database_failure_has_no_sensitive_output(bootstrap):
    bootstrap.side_effect = SQLAlchemyError("private-error")
    result = CliRunner().invoke(cli.app, ["bootstrap-admin"], input=PAYLOAD)
    assert result.exit_code == 1 and result.output == "Administrator bootstrap failed.\n"
