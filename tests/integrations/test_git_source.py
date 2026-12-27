import json
import subprocess
from datetime import UTC, datetime, timedelta, timezone

import pytest

from logwarden.core.config import Settings
from logwarden.evidence.schemas import GitContext
from logwarden.integrations.git import MAX_COMMITS, GitClient
from logwarden.services.schemas import DeploymentCreate
from tests.support.git_history import build_history

NOW = datetime(2026, 1, 2, 10, tzinfo=UTC)
DAY = timedelta(days=1)
SECOND = timedelta(seconds=1)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/test")
    monkeypatch.setenv("GIT_SOURCE_ROOT", str(tmp_path))
    monkeypatch.setenv("GIT_SOURCES", json.dumps({"payments": "billing service"}))
    monkeypatch.setenv("GIT_LOOKBACK_HOURS", "24")
    return GitClient(Settings(_env_file=None))


def test_history_uses_incident_time_and_only_commit_metadata(client, tmp_path, monkeypatch):
    repo = tmp_path / "billing service"
    build_history(repo, [
        (NOW - DAY - SECOND, "old"),
        (NOW - DAY, "adjust pool"),
        (NOW, "Исправить таймаут\n\nprivate body"),
        (NOW + SECOND, "post-incident change"),
    ])
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "unrelated"))
    result = client.capture("payments", NOW.astimezone(timezone(timedelta(hours=3))))
    assert result.status == "available" and not result.truncated
    assert (result.window_start, result.window_end) == (NOW - DAY, NOW)
    current, first = result.commits
    assert current.summary == "Исправить таймаут" and current.committed_at == NOW
    assert first.summary == "adjust pool" and first.committed_at == NOW - DAY
    assert current.reference == "git:" + current.commit_sha
    assert len(current.commit_sha) == 40 and current.commit_sha != first.commit_sha
    for private in ("private body", "local@example.test", "billing service", "post-incident change"):
        assert private not in result.model_dump_json()


def test_history_limits_length_and_count(client, tmp_path):
    build_history(tmp_path / "billing service", [
        (NOW - n * SECOND, str(n) + "x" * 1000) for n in reversed(range(MAX_COMMITS + 3))
    ])
    result = client.capture("payments", NOW)
    assert result.truncated and len(result.commits) == MAX_COMMITS
    assert all(len(item.summary) == 240 for item in result.commits)
    assert result.commits[0].committed_at == NOW
    assert result.commits[-1].committed_at == NOW - (MAX_COMMITS - 1) * SECOND


def test_filters_sensitive_subjects_without_losing_commit_reference(client, tmp_path):
    build_history(tmp_path / "billing service", [(NOW, "password=private-value")])
    result = client.capture("payments", NOW)
    item, = result.commits
    assert item.summary == "[subject omitted]" and item.commit_sha
    assert "private-value" not in result.model_dump_json()


def test_empty_window_is_distinct_from_unavailable_repository(client, tmp_path):
    build_history(tmp_path / "billing service", [(NOW - DAY, "prior release")])
    result = client.capture("payments", NOW + timedelta(microseconds=1))
    assert result.status == "available" and result.commits == () and not result.truncated


def test_unconfigured_service_skips_git(client, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("No Git call expected")

    monkeypatch.setattr(subprocess, "run", unexpected)
    assert client.capture("orders", NOW) is None


@pytest.mark.parametrize("reason", ["missing", "absolute", "escape", "not-a-repository", "gitfile"])
def test_requires_standalone_checkout_under_root(client, tmp_path, reason, monkeypatch):
    repo = tmp_path / "billing service"
    if reason != "missing":
        repo.mkdir()
    if reason == "absolute":
        client.sources["payments"] = repo
        (repo / ".git").mkdir()
    if reason == "escape":
        client.sources["payments"] = repo.relative_to(tmp_path) / ".."
        (tmp_path / ".git").mkdir()
    if reason == "gitfile":
        (repo / ".git").write_text("gitdir: ../outside", encoding="utf-8")

    def unexpected(*args, **kwargs):
        pytest.fail("Invalid path must fail before invoking Git")

    monkeypatch.setattr(subprocess, "run", unexpected)
    result = client.capture("payments", NOW)
    assert result.status == "unavailable" and not result.commits
    assert str(tmp_path) not in result.model_dump_json()


@pytest.mark.parametrize("error", [FileNotFoundError(), subprocess.TimeoutExpired("git", 5)])
def test_missing_git_or_timeout_is_optional(client, tmp_path, monkeypatch, error):
    (tmp_path / "billing service" / ".git").mkdir(parents=True)

    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(subprocess, "run", fail)
    result = client.capture("payments", NOW)
    assert result.status == "unavailable" and not result.commits


@pytest.mark.parametrize(("ref", "expected"), [("HEAD", "available"), ("HEAD^{tree}", "unavailable")])
def test_deployment_requires_exact_commit_even_outside_history_window(client, tmp_path, ref, expected):
    repo = tmp_path / "stable"
    build_history(repo, [(NOW - DAY - SECOND, "old release")])
    sha = subprocess.check_output(["git", "rev-parse", ref], cwd=repo, text=True).strip()
    context = GitContext(
        git_repository="stable", deployment=DeploymentCreate(commit_sha=sha, deployed_at=NOW),
    )
    result = client.capture_deployment(context, NOW)
    assert result.status == expected and not result.commits
