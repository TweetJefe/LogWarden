import math
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

from logwarden.core.config import Settings
from logwarden.evidence.filters import SENSITIVE
from logwarden.evidence.items import GitEvidence
from logwarden.evidence.schemas import GitSnapshot

MAX_COMMITS = 20
MAX_SUBJECT_CHARS = 240
OMITTED_SUBJECT = "[subject omitted]"
GIT_TIMEOUT_SECONDS = 5


class GitClient:
    def __init__(self, settings: Settings):
        self.root = settings.git_source_root
        self.sources = settings.git_sources
        self.lookback = timedelta(hours=settings.git_lookback_hours)

    def capture(self, service_name: str, occurred_at: datetime) -> GitSnapshot | None:
        relative = self.sources.get(service_name)
        if relative is None:
            return None
        if occurred_at.tzinfo is None:
            raise ValueError("Git history requires a timezone-aware incident time")
        end = occurred_at.astimezone(UTC)
        start = end - self.lookback
        try:
            repository = self._repository(relative)
            records = self._history(repository, start, end)
            commits = tuple(self._parse(record) for record in records[:MAX_COMMITS])
        except (OSError, RuntimeError, subprocess.SubprocessError, ValueError, OverflowError):
            return GitSnapshot(status="unavailable", window_start=start, window_end=end)
        return GitSnapshot(
            status="available", window_start=start, window_end=end,
            commits=commits, truncated=len(records) > MAX_COMMITS,
        )

    def _repository(self, relative: Path) -> Path:
        if relative.anchor or ".." in relative.parts:
            raise ValueError("Expected a relative repository path")
        root = self.root.resolve(strict=True)
        repository = (root / relative).resolve(strict=True)
        if not repository.is_relative_to(root):
            raise ValueError("Repository outside configured root")
        metadata = repository / ".git"
        if not metadata.is_dir() or metadata.resolve(strict=True) != metadata or (metadata / "commondir").exists():
            raise ValueError("Expected a standalone Git checkout")
        return repository

    @staticmethod
    def _history(repository: Path, start: datetime, end: datetime) -> list[bytes]:
        env = {key: os.environ[key] for key in ("PATH", "SystemRoot", "WINDIR") if key in os.environ}
        env.update(
            GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
            GIT_OPTIONAL_LOCKS="0", GIT_ALLOW_PROTOCOL="", GIT_NO_LAZY_FETCH="1",
        )
        result = subprocess.run(
            [
                "git", "--no-pager", "--no-replace-objects", "-c", f"safe.directory={repository.as_posix()}",
                f"--git-dir={repository / '.git'}", "log", "--no-patch", "--no-notes", "--no-show-signature",
                "--no-decorate", "--no-color", "--encoding=UTF-8", "-z", "--format=%H%x09%ct%x09%<(512,trunc)%s",
                f"--since-as-filter=@{math.ceil(start.timestamp())}", f"--until=@{math.floor(end.timestamp())}",
                f"--max-count={MAX_COMMITS + 1}", "HEAD", "--",
            ],
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=GIT_TIMEOUT_SECONDS, check=True,
        )
        return result.stdout.rstrip(b"\0").split(b"\0") if result.stdout else []

    @staticmethod
    def _parse(record: bytes) -> GitEvidence:
        sha, timestamp, subject = record.decode("utf-8", errors="replace").split("\t", 2)
        title = " ".join("".join(c if c.isprintable() else " " for c in subject).split())
        if not title or SENSITIVE.search(title):
            title = OMITTED_SUBJECT
        return GitEvidence(
            commit_sha=sha, committed_at=datetime.fromtimestamp(int(timestamp), UTC), summary=title[:MAX_SUBJECT_CHARS],
        )
