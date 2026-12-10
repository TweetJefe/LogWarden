import json

import pytest

from logwarden.core.config import Settings
from logwarden.integrations.log_source import LogSourceClient
from logwarden.logs.exceptions import LogSourceError


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/test")
    monkeypatch.setenv("LOG_SOURCE_ROOT", str(tmp_path))
    monkeypatch.setenv("LOG_SOURCES", json.dumps({"payments": "billing/app.jsonl"}))
    return LogSourceClient(Settings(_env_file=None))


def test_reads_file_configured_for_service(tmp_path, client):
    directory = tmp_path / "billing"
    directory.mkdir()
    record = {
        "timestamp": "2026-01-02T03:04:05Z",
        "level": "ERROR",
        "service_name": "payments",
        "message": "payment timed out",
    }
    (directory / "app.jsonl").write_text("\n" + json.dumps(record), encoding="utf-8")

    [item] = client.read("payments")

    assert item.line_number == 2
    assert item.entry.message == "payment timed out"


def test_rejects_unconfigured_service_even_if_file_exists(tmp_path, client):
    (tmp_path / "unknown.jsonl").touch()

    with pytest.raises(LogSourceError, match="No log source configured"):
        list(client.read("unknown.jsonl"))


def test_reports_missing_file_for_configured_service(tmp_path, client):
    directory = tmp_path / "billing"
    directory.mkdir()
    path = directory / "app.jsonl"
    path.touch()
    path.unlink()

    with pytest.raises(LogSourceError, match="existing regular file"):
        list(client.read("payments"))
