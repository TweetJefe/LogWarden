import subprocess
import sys
from unittest.mock import AsyncMock

import pytest
from typer.testing import CliRunner

from logwarden import cli
from logwarden.users.exceptions import UsernameTakenError


TEST_USERNAME = "alex"
TEST_PASSWORD = "StrongTestPassword123!"


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


@pytest.fixture
def mock_create_admin(monkeypatch) -> AsyncMock:
    mock = AsyncMock()

    monkeypatch.setattr(
        cli,
        "_create_admin",
        mock,
    )

    return mock


def test_cli_module_help():
    result = subprocess.run(
        [sys.executable, "-m", "logwarden.cli", "--help"],
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert result.returncode == 0, result.stderr
    assert "create-admin" in result.stdout


def test_create_admin_success(
    runner: CliRunner,
    mock_create_admin: AsyncMock,
):
    result = runner.invoke(
        cli.app,
        ["create-admin"],
        input=f"{TEST_USERNAME}\n{TEST_PASSWORD}\n{TEST_PASSWORD}\n",
    )

    assert result.exit_code == 0
    assert "created successfully" in result.output
    assert TEST_PASSWORD not in result.output

    mock_create_admin.assert_awaited_once()


def test_username_taken(
    runner: CliRunner,
    mock_create_admin: AsyncMock,
):
    mock_create_admin.side_effect = UsernameTakenError()
    result = runner.invoke(
        cli.app,
        ["create-admin"],
        input=f"{TEST_USERNAME}\n{TEST_PASSWORD}\n{TEST_PASSWORD}\n",
    )

    assert result.exit_code == 1
    assert "Username already taken" in result.output


@pytest.mark.parametrize(
    "username,password",
    [
        ("ab", TEST_PASSWORD),
        ("Strong", TEST_PASSWORD),
        ("alyx", "short"),
        ("alyx", "a" * 129),
    ],
)
def test_invalid_credentials(
    runner: CliRunner,
    mock_create_admin: AsyncMock,
    username: str,
    password: str,
):
    result = runner.invoke(
        cli.app,
        ["create-admin"],
        input=f"{username}\n{password}\n{password}\n",
    )

    assert result.exit_code == 2
    mock_create_admin.assert_not_awaited()


def test_password_confirmation_mismatch(
    runner: CliRunner,
    mock_create_admin: AsyncMock,
):
    wrong_password = "password123"
    result = runner.invoke(
        cli.app,
        ["create-admin"],
        input=f"{TEST_USERNAME}\n{TEST_PASSWORD}\n{wrong_password}\n",
    )

    assert result.exit_code == 1
    assert "The two entered values do not match" in result.output

    mock_create_admin.assert_not_awaited()