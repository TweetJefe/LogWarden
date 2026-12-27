import subprocess
from datetime import UTC, datetime, timedelta

import pytest

from logwarden.core.config import Settings
from logwarden.evidence.git_diff import MAX_FILES, MAX_HUNKS, changed_files, with_hunks
from logwarden.evidence.schemas import GitContext
from logwarden.integrations.git import MAX_DIFF_BYTES, GitClient
from logwarden.services.schemas import DeploymentCreate
from tests.support.git_history import build_history

WHEN = datetime(2026, 1, 2, tzinfo=UTC)


def context(base, target):
    return GitContext(
        git_repository="app",
        previous_deployment=DeploymentCreate(commit_sha=base, deployed_at=WHEN - timedelta(minutes=5)),
        deployment=DeploymentCreate(commit_sha=target, deployed_at=WHEN),
    )


@pytest.fixture
def client(tmp_path):
    return GitClient(Settings(
        _env_file=None, database_url="postgresql://localhost/test", git_source_root=tmp_path,
        git_diff_include_code=False,
    ))


def revisions(tmp_path, before, after):
    repo = tmp_path / "app"
    build_history(repo, [(WHEN, "Base"), (WHEN, "Release")], trees=[before, after])
    return subprocess.check_output(["git", "rev-list", "--reverse", "HEAD"], cwd=repo, text=True).splitlines()


def test_patch_ranges_and_reverse_transition_do_not_read_worktree(client, tmp_path):
    path = "src/payment pool.py"
    base, target = revisions(tmp_path, {path: b"start\nsize = 30\nend\n"}, {path: b"start\nsize = 1\nretry()\nend\n"})
    (tmp_path / "app/src").mkdir()
    (tmp_path / "app" / path).write_text("uncommitted", encoding="utf-8")
    diff = client.capture_diff(context(base, target))
    assert diff.status == "available" and not diff.truncated
    file, = diff.files
    assert (file.path, file.change) == (path, "modified")
    hunk, = file.hunks
    assert (hunk.old_start, hunk.removed, hunk.new_start, hunk.added) == (2, 1, 2, 2)
    assert not hunk.preview
    client.include_code = True
    rollback = client.capture_diff(context(target, base))
    reverted, = rollback.files[0].hunks
    assert (reverted.removed, reverted.added) == (2, 1)
    assert reverted.preview == ("-size = 1", "-retry()", "+size = 30")
    assert "size =" not in rollback.model_dump_json() and "size =" not in repr(rollback)


def test_changes_filter_binary_sensitive_paths_and_secret_values(client, tmp_path):
    base, target = revisions(tmp_path, {"old.py": b"pass\n", "removed.js": b"deleteMe\n"}, {
        "moved.py": b"pass\n", "added.kt": b"call()\n", "binary.py": b"\x00bad",
        ".env": b"unsafe\n", "secret.py": b"private\n", "app.py": b"password = 'private'\n",
    })
    client.include_code = True
    diff = client.capture_diff(context(base, target))
    assert diff.truncated and diff.status == "available"
    files = {f.path: f for f in diff.files}
    assert set(files) == {"moved.py", "removed.js", "added.kt", "app.py"}
    assert files["moved.py"].change == "renamed" and files["moved.py"].previous_path == "old.py"
    assert files["removed.js"].change == "deleted" and files["removed.js"].hunks[0].added == 0
    assert files["added.kt"].change == "added" and files["added.kt"].hunks[0].removed == 0
    assert files["app.py"].hunks[0].preview == ()


def test_unknown_commit_is_distinct_from_redeploy_and_missing_baseline(client, tmp_path):
    base, target = revisions(tmp_path, {}, {"main.py": b"pass\n"})
    assert client.capture_diff(GitContext(git_repository="app", deployment=context(base, target).deployment)) is None
    diff = client.capture_diff(context(target, target))
    assert diff.status == "available" and not diff.files and not diff.truncated
    for first, last in ((base, "a" * 40), ("b" * 40, target)):
        unavailable = client.capture_diff(context(first, last))
        assert unavailable.status == "unavailable" and not unavailable.files


def test_large_patch_is_skipped_without_losing_other_changes(client, tmp_path):
    base, target = revisions(tmp_path, {}, {"big.py": b"x" * (MAX_DIFF_BYTES + 1), "ok.py": b"return 1\n"})
    diff = client.capture_diff(context(base, target))
    assert diff.truncated and [f.path for f in diff.files] == ["ok.py"]


def test_file_and_hunk_caps_and_unsafe_names():
    header = b":000000 100644 0000000 abcd123 A\0"
    names = [b"../outside.py", b"/home/user.py", b"bad\nname.js", b".git/file.py", b"bad\xff.py"]
    names.extend(f"{i}.py".encode() for i in range(MAX_FILES + 1))
    files, truncated = changed_files(b"".join(header + name + b"\0" for name in names))
    assert truncated and len(files) == MAX_FILES and files[0].path == "0.py"
    patch = b"@@ -0,0 +1 @@ ignored context\n+one\n" * (MAX_HUNKS + 1)
    change = with_hunks(files[0], patch, include_code=True)
    assert change.truncated and len(change.hunks) == MAX_HUNKS and change.hunks[0].preview == ("+one",)


def test_directory_replacing_file_does_not_contribute_unrelated_hunks(client, tmp_path):
    base, target = revisions(tmp_path, {"app.py": b"old()\n"}, {"app.py/.env": b"internal-only\n"})
    client.include_code = True
    diff = client.capture_diff(context(base, target))
    assert diff.status == "available" and diff.truncated
    assert not any(hunk.added or hunk.preview for file in diff.files for hunk in file.hunks)


def test_git_diff_time_limit_is_optional(client, tmp_path, monkeypatch):
    base, target = revisions(tmp_path, {}, {"main.py": b"start()\n"})
    monkeypatch.setattr("logwarden.integrations.git.GIT_TIMEOUT_SECONDS", 0)
    result = client.capture_diff(context(base, target))
    assert result.status == "unavailable" and result.files == ()
