import subprocess
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from logwarden.core.config import Settings
from logwarden.evidence.code_search import CodeSearchQuery, SymbolMatch
from logwarden.evidence.schemas import GitContext
from logwarden.evidence.stack_trace import parse_stack_trace
from logwarden.integrations.git import GitClient
from logwarden.services.schemas import DeploymentCreate
from tests.support.git_history import build_history


def settings(**overrides):
    return Settings(_env_file=None, database_url="postgresql://localhost/test", **overrides)


@pytest.mark.parametrize("path", ["", "../lib", "/src", "C:/src", ".git", "a//b", "src/*", "src/..", "src/ ", "x\\y"])
def test_invalid_path_rejected_at_startup(path):
    with pytest.raises(ValidationError):
        settings(git_code_allowed_paths=[path])


@pytest.mark.parametrize("key,value", [
    ("max_tool_calls", 3), ("max_tool_bytes", -1), ("max_http_attempts", 0),
    ("max_output_tokens", 0), ("max_input_bytes", 0),
])
def test_invalid_budget_rejected_at_startup(key, value):
    with pytest.raises(ValidationError):
        settings(**{f"git_code_{key}": value})


@pytest.fixture
def deployment(tmp_path):
    repo = tmp_path / "app"
    now = datetime(2026, 1, 2, tzinfo=UTC)
    old = now - timedelta(minutes=5)
    moved = b"def moved(): pass\n"
    build_history(repo, [(old, "Base"), (now, "Deploy")], trees=[
        {"src/private/old.py": moved},
        {
            "src/moved.py": moved,
            "src/pay.py": b"def charge(): return 1\n",
            "src/private/db.py": b"def charge(): return 2\n",
            "src/restricted.py": b"def charge(): return 3\n",
            "src2/lib.py": b"def charge(): return 4\n",
        },
    ])
    base, target = subprocess.check_output(["git", "rev-list", "--reverse", "HEAD"], cwd=repo, text=True).splitlines()
    return GitContext(
        git_repository="app", previous_deployment=DeploymentCreate(commit_sha=base, deployed_at=old),
        deployment=DeploymentCreate(commit_sha=target, deployed_at=now),
    )


@pytest.mark.parametrize("allowed", ['["src"]', '["src/pay.py"]', "[]"])
def test_paths_apply_to_search_read_stack_and_both_sides_of_rename(monkeypatch, tmp_path, deployment, allowed):
    monkeypatch.setenv("GIT_CODE_ALLOWED_PATHS", allowed)
    monkeypatch.setenv("GIT_CODE_DENIED_PATHS", '["src/private","src/restricted.py"]')
    client = GitClient(settings(
        git_source_root=tmp_path, git_context_include_code=True, git_code_tools_enabled=True, git_diff_include_code=True,
    ))
    expected = {"src/pay.py"}
    if allowed == "[]":
        expected.add("src2/lib.py")
    paths = ["src/pay.py", "src/private/db.py", "src/restricted.py", "src2/lib.py"]
    traces = tuple(parse_stack_trace(f'File "{path}", line 1, in charge', i) for i, path in enumerate(paths, 1))
    code = client.capture_code(deployment, traces)
    assert {location.path for location in code.locations} == expected
    diff = client.capture_diff(deployment)
    assert diff.truncated and {file.path for file in diff.files} == expected
    result = client.search_code(deployment, CodeSearchQuery(symbols=("charge",)))
    assert {match.path for match in result.matches} == expected
    for path in paths:
        match = SymbolMatch(path=path, symbol="charge", line_number=1, kind="function_definition")
        assert bool(client.read_match(deployment, match)) == (path in expected)
