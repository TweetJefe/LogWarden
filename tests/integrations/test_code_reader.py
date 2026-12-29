import json
import subprocess
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from logwarden.core.config import Settings
from logwarden.evidence.code import MAX_LOCATIONS, collect_code
from logwarden.evidence.schemas import GitContext
from logwarden.evidence.stack_trace import parse_stack_trace
from logwarden.integrations.git import MAX_SOURCE_BYTES, GitClient
from logwarden.investigations.agents.contracts import GitAnalysisDraft
from logwarden.investigations.workflow import run_investigation
from logwarden.services.schemas import DeploymentCreate
from logwarden.workers.runner import analyze_snapshot, capture_git
from tests.support.git_history import build_history
from tests.support.reports import draft, snapshot

WHEN = datetime(2026, 1, 2, tzinfo=UTC)


@pytest.fixture
def client(tmp_path):
    return GitClient(Settings(
        _env_file=None, database_url="postgresql://localhost/test", git_source_root=tmp_path,
        git_diff_include_code=False, git_context_include_code=True,
    ))


def releases(root, *trees):
    repo = root / "app"
    commits = [(WHEN - timedelta(hours=len(trees) - i), f"version {i}") for i in range(len(trees))]
    build_history(repo, commits, trees=list(trees))
    shas = subprocess.check_output(["git", "rev-list", "--reverse", "HEAD"], cwd=repo, text=True).splitlines()
    return [DeploymentCreate(commit_sha=sha, deployed_at=when) for sha, (when, _) in zip(shas, commits, strict=True)]


def frame(path, line=1, log=1):
    return parse_stack_trace(f'File "{path}", line {line}, in run', log)


def test_pinned_code_matches_diff_line_without_worktree_or_later_release(client, tmp_path):
    path = "src/db.py"
    base, target, head = releases(
        tmp_path, {path: b"one\ntwo\nthree\nfour\npool = 40\nsix\nseven\neight\nnine\n"},
        {path: b"one\ntwo\nthree\nfour\npool = 1\nsix\nseven\neight\nnine\n"}, {path: b"later\n"},
    )
    (tmp_path / "app/src").mkdir()
    (tmp_path / "app" / path).write_bytes(b"worktree\n")
    context = GitContext(git_repository="app", deployment=target, previous_deployment=base)
    diff = client.capture_diff(context)
    result = client.capture_code(context, (frame(path, 5, 6), frame("/opt/db.py", 5, 2), frame(path, 9)), diff)
    assert result.status == "available" and result.commit_sha == target.commit_sha != head.commit_sha
    changed, unchanged = result.locations
    assert (changed.start_line, changed.line_number, changed.end_line) == (2, 5, 8)
    assert changed.log_line_numbers == (2, 6) and changed.changed_in_deployment is True
    assert changed.preview == ("two", "three", "four", "pool = 1", "six", "seven", "eight")
    assert unchanged.changed_in_deployment is False and unchanged.end_line == 9
    assert "pool =" not in result.model_dump_json() and "pool =" not in repr(result)


def test_unique_path_and_jvm_package_disambiguate_only_when_supported(client, tmp_path):
    release, = releases(tmp_path, {
        "db.py": b"root\n", "src/db.py": b"src\n", "other/db.py": b"other\n",
        "src/main/java/com/shop/Order.java": b"order\n", "src/test/java/org/test/Order.java": b"test\n",
        "web/src/main.ts": b"start()\n",
    })
    context = GitContext(git_repository="app", deployment=release)
    traces = (
        frame("/opt/db.py"), frame("missing/db.py"), frame("src/db.py"),
        parse_stack_trace("at com.shop.Order.get(Order.java:1)", 4),
        parse_stack_trace("at com.other.Order.get(Order.java:1)", 5),
        parse_stack_trace("at run (src/main.ts:1:3)", 6),
    )
    result = client.capture_code(context, traces)
    assert [loc.path for loc in result.locations] == ["src/db.py", "src/main/java/com/shop/Order.java", "web/src/main.ts"]
    assert all(loc.changed_in_deployment is None for loc in result.locations)
    assert result.locations[0].log_line_numbers == (1,)


def test_missing_invalid_out_of_range_and_oversized_files_are_optional(client, tmp_path):
    release, = releases(tmp_path, {
        "bin.py": b"\x00bad", "big.py": b"a" * (MAX_SOURCE_BYTES + 1), "bad.py": b"\xff",
        "link.py": b"version https://git-lfs.github.com/spec/v1\noid sha256:abc\n",
        "ok.py": b"line 1\r\nline 2\r\n", "secret.py": b"private\n",
    })
    traces = tuple(frame(p) for p in ("bin.py", "big.py", "bad.py", "link.py", "missing.py"))
    traces += (frame("ok.py", 3), frame("/tmp/site-packages/ok.py"), frame("ok.py", 2))
    context = GitContext(git_repository="app", deployment=release)
    result = client.capture_code(context, traces)
    assert result.truncated
    valid, = result.locations
    assert valid.line_number == 2 and valid.preview == ("line 1", "line 2")
    assert client.capture_code(GitContext(git_repository="app"), traces) is None
    assert client.capture_code(context, ()) is None
    missing = release.model_copy(update={"commit_sha": "a" * 40})
    unavailable = client.capture_code(GitContext(git_repository="app", deployment=missing), traces)
    assert unavailable.status == "unavailable" and not unavailable.locations


def test_context_permission_is_independent_and_filters_whole_window(client, tmp_path):
    release, = releases(tmp_path, {
        "db.py": b"connect()\n", "user.py": b"request()\npassword='hidden'\n",
        "other.py": b"start()\n" + b"x" * 400,
    })
    context = GitContext(git_repository="app", deployment=release)
    traces = tuple(frame(p) for p in ("db.py", "user.py", "other.py"))
    locations = client.capture_code(context, traces).locations
    assert [loc.preview for loc in locations] == [("connect()",), (), ()]
    client.include_code = True
    client.include_context = False
    assert all(not loc.preview for loc in client.capture_code(context, traces).locations)


def test_tree_links_and_submodules_do_not_trigger_blob_reads():
    tree = b"120000 blob " + b"a" * 40 + b"\tlink.py\0" + b"160000 commit " + b"b" * 40 + b"\tother.py\0"
    traces = (frame("link.py"), frame("other.py"))
    locations, _ = collect_code(tree, traces, pytest.fail, diff=None, include_code=True)
    assert not locations


def test_repeated_frames_read_one_blob_and_limit_locations():
    oid = "a" * 40
    tree = f"100644 blob {oid}\tsrc/db.py\0".encode()
    calls = []

    def read(blob):
        calls.append(blob)
        return b"x\n" * 30

    traces = tuple(frame("db.py", i) for i in range(1, MAX_LOCATIONS + 3))
    locations, truncated = collect_code(tree, traces, read, diff=None, include_code=True)
    assert calls == [oid] and truncated and len(locations) == MAX_LOCATIONS


@pytest.mark.anyio
async def test_first_deployment_outside_lookback_reaches_only_git_analyst(client, tmp_path):
    release, = releases(tmp_path, {"src/db.py": b"def acquire():\n    return pool.wait()\n"})
    evidence = snapshot([("ERROR", "database timeout")])
    evidence.window_start = evidence.window_end = WHEN + timedelta(days=5)
    evidence.git_context = GitContext(git_repository="app", deployment=release)
    row, = evidence.lines
    row.raw_line = json.dumps({
        **json.loads(row.raw_line), "timestamp": evidence.window_start.isoformat(),
        "stack_trace": 'File "src/db.py", line 2, in acquire',
    })
    result = analyze_snapshot(evidence)
    await capture_git(evidence, result, client)
    assert result.git_diff is None
    assert "pool.wait()" not in result.model_dump_json()
    log = AsyncMock(return_value=draft(1))
    git = AsyncMock(return_value=GitAnalysisDraft(
        summary="The frame involves a pool wait", hypotheses=[], next_steps=["Check pool usage"],
    ))
    state = await run_investigation(
        evidence, log, git_evidence=result.git.commits, git_analyzer=git, code_context=result.code_context,
    )
    git.assert_awaited_once()
    payload = json.loads(git.await_args.args[0])
    assert payload["code_context"]["commit_sha"] == release.commit_sha
    assert payload["code_context"]["snippets"][0]["lines"][1] == "    return pool.wait()"
    assert "pool.wait()" not in str(log.await_args) and "pool.wait()" not in state.model_dump_json()
