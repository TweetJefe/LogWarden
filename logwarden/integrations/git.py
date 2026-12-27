import math
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Timer
from time import monotonic

from logwarden.core.config import Settings
from logwarden.evidence.code import CONTEXT_RADIUS, CodeContext, collect_code, source_blob, source_lines, source_window
from logwarden.evidence.code_access import CodeAccess
from logwarden.evidence.code_search import MAX_MATCHES, CodeSearchQuery, CodeSearchResult, SymbolMatch
from logwarden.evidence.filters import SENSITIVE
from logwarden.evidence.git_diff import DeploymentDiff, changed_files, with_hunks
from logwarden.evidence.items import GitEvidence
from logwarden.evidence.schemas import GitContext, GitSnapshot
from logwarden.evidence.stack_trace import StackTrace
from logwarden.integrations.code_search import LANGUAGES, find_symbols

MAX_COMMITS = 20
MAX_SUBJECT_CHARS = 240
OMITTED_SUBJECT = "[subject omitted]"
GIT_TIMEOUT_SECONDS = 5
MAX_DIFF_BYTES = 128 * 1024
MAX_TREE_BYTES = 4 * 1024 * 1024
MAX_SOURCE_BYTES = 256 * 1024
MAX_SEARCH_FILES = 24
MAX_SEARCH_BYTES = 512 * 1024
DIFF_OPTIONS = ("diff", "--no-ext-diff", "--no-textconv", "--no-color", "--ignore-submodules=all")


class GitOutputTooLarge(ValueError):
    pass


class GitClient:
    def __init__(self, settings: Settings):
        self.root = settings.git_source_root
        self.include_code = settings.git_diff_include_code
        self.include_context = settings.git_context_include_code
        self.access = CodeAccess(settings.git_code_allowed_paths, settings.git_code_denied_paths)
        self.max_tool_calls = settings.git_code_max_tool_calls
        self.max_tool_bytes = settings.git_code_max_tool_bytes
        self.max_http_attempts = settings.git_code_max_http_attempts
        self.max_input_bytes = settings.git_code_max_input_bytes
        self.max_output_tokens = settings.git_code_max_output_tokens
        self.code_tools_enabled = (
            self.include_context and settings.git_code_tools_enabled and self.max_tool_calls > 0 and self.max_tool_bytes > 0
        )
        self.sources = settings.git_sources
        self.lookback = timedelta(hours=settings.git_lookback_hours)

    def capture(self, service_name: str, occurred_at: datetime) -> GitSnapshot | None:
        relative = self.sources.get(service_name)
        if relative is None:
            return None
        return self._capture(relative, occurred_at, "HEAD")

    def capture_deployment(self, context: GitContext, occurred_at: datetime) -> GitSnapshot:
        if not context.git_repository or context.deployment is None or context.deployment.deployed_at > occurred_at:
            raise ValueError("Expected a deployment at or before the incident")
        return self._capture(Path(context.git_repository), occurred_at, context.deployment.commit_sha)

    def capture_code(
        self, context: GitContext, traces: tuple[StackTrace, ...], diff: DeploymentDiff | None = None,
    ) -> CodeContext | None:
        release = context.deployment
        if not context.git_repository or not release or not traces:
            return None
        result = CodeContext(commit_sha=release.commit_sha, deployed_at=release.deployed_at, status="unavailable")
        if diff and (diff.target_sha != release.commit_sha or diff.target_deployed_at != release.deployed_at):
            diff = None
        try:
            repository = self._repository(Path(context.git_repository))
            deadline = monotonic() + GIT_TIMEOUT_SECONDS
            self._verify(repository, release.commit_sha, deadline=deadline)
            tree = self._git(
                repository, "ls-tree", "-r", "-z", "--full-tree", release.commit_sha, "--",
                deadline=deadline, max_bytes=MAX_TREE_BYTES,
            )

            def read_blob(oid: str) -> bytes | None:
                try:
                    return self._git(repository, "cat-file", "blob", oid, deadline=deadline, max_bytes=MAX_SOURCE_BYTES)
                except GitOutputTooLarge:
                    return None

            locations, truncated = collect_code(
                tree, traces, read_blob, diff=diff, include_code=self.include_context, access=self.access,
            )
            return result.model_copy(update={"status": "available", "locations": locations, "truncated": truncated})
        except (OSError, RuntimeError, subprocess.SubprocessError, ValueError, OverflowError):
            return result

    def read_match(self, context: GitContext, match: SymbolMatch) -> tuple[int, tuple[str, ...]] | None:
        release = context.deployment
        if not self.code_tools_enabled or not context.git_repository or not release or not self.access.permits(match.path):
            return None
        try:
            repository = self._repository(Path(context.git_repository))
            deadline = monotonic() + GIT_TIMEOUT_SECONDS
            self._verify(repository, release.commit_sha, deadline=deadline)
            record = self._git(
                repository, "ls-tree", "-z", "--full-tree", release.commit_sha, "--", match.path,
                deadline=deadline, max_bytes=4096,
            )
            header, raw = record.removesuffix(b"\0").split(b"\t", 1)
            blob = source_blob(header, raw)
            if not blob or blob[0] != match.path:
                return None
            lines = source_lines(self._git(
                repository, "cat-file", "blob", blob[1], deadline=deadline, max_bytes=MAX_SOURCE_BYTES,
            ))
            if match.line_number > len(lines):
                return None
            start = max(1, match.line_number - CONTEXT_RADIUS)
            window = source_window(lines, start, match.line_number + CONTEXT_RADIUS)
            return (start, window) if window else None
        except (OSError, RuntimeError, subprocess.SubprocessError, ValueError, OverflowError):
            return None

    def search_code(
        self, context: GitContext, query: CodeSearchQuery, *, preferred_paths: tuple[str, ...] = (),
    ) -> CodeSearchResult | None:
        release = context.deployment
        if not context.git_repository or not release:
            return None
        sha = release.commit_sha
        result = CodeSearchResult(commit_sha=sha, symbols=query.symbols, status="unavailable")
        try:
            repository = self._repository(Path(context.git_repository))
            deadline = monotonic() + GIT_TIMEOUT_SECONDS
            self._verify(repository, sha, deadline=deadline)
            candidates = self._search_candidates(repository, sha, query.symbols, deadline)
            candidates.sort(key=lambda item: item[0] not in preferred_paths)
            matches = []
            symbols = set(query.symbols)
            remaining = MAX_SEARCH_BYTES
            truncated = len(candidates) > MAX_SEARCH_FILES
            for path, oid in candidates[:MAX_SEARCH_FILES]:
                if monotonic() >= deadline or remaining <= 0:
                    truncated = True
                    break
                try:
                    data = self._git(
                        repository, "cat-file", "blob", oid, deadline=deadline, max_bytes=min(remaining, MAX_SOURCE_BYTES),
                    )
                    remaining -= len(data)
                    matches.extend(find_symbols(path, data, symbols, deadline))
                except (GitOutputTooLarge, TimeoutError, OverflowError, RecursionError, IndexError):
                    truncated = True
            matches.sort(key=lambda item: (not item.kind.endswith("_definition"), item.kind == "reference"))
            return result.model_copy(update={
                "status": "available", "matches": tuple(matches[:MAX_MATCHES]),
                "truncated": truncated or len(matches) > MAX_MATCHES,
            })
        except (OSError, RuntimeError, subprocess.SubprocessError, ValueError, OverflowError):
            return result

    def _search_candidates(
        self, repository: Path, sha: str, symbols: tuple[str, ...], deadline: float,
    ) -> list[tuple[str, str]]:
        patterns = [arg for symbol in symbols for arg in ("-e", symbol)]
        if all(symbol.isascii() and "$" not in symbol for symbol in symbols):
            patterns.insert(0, "-w")
        raw = self._git(
            repository, "grep", "--no-color", "--no-textconv", "--no-recurse-submodules", "--threads=1",
            "--full-name", "-I", "-F", "-l", "-z", *patterns, sha, "--", *self.access.grep_paths(),
            deadline=deadline, max_bytes=MAX_TREE_BYTES, allow_no_match=True,
        )
        prefix = sha.encode("ascii") + b":"
        paths = {item[len(prefix):] for item in raw.split(b"\0") if item.startswith(prefix)}
        if not paths:
            return []
        tree = self._git(
            repository, "ls-tree", "-r", "-z", "--full-tree", sha, "--",
            deadline=deadline, max_bytes=MAX_TREE_BYTES,
        )
        candidates = []
        for record in tree.split(b"\0"):
            if not record:
                continue
            header, path = record.split(b"\t", 1)
            if path not in paths:
                continue
            blob = source_blob(header, path)
            if blob and self.access.permits(blob[0]) and Path(blob[0]).suffix.lower() in LANGUAGES:
                candidates.append(blob)
        return candidates

    def capture_diff(self, context: GitContext) -> DeploymentDiff | None:
        base = context.previous_deployment
        target = context.deployment
        if not context.git_repository or not base or not target or base.deployed_at >= target.deployed_at:
            return None
        result = DeploymentDiff(
            base_sha=base.commit_sha, target_sha=target.commit_sha, status="unavailable",
            base_deployed_at=base.deployed_at, target_deployed_at=target.deployed_at,
        )
        try:
            repository = self._repository(Path(context.git_repository))
            deadline = monotonic() + GIT_TIMEOUT_SECONDS
            revisions = (base.commit_sha, target.commit_sha)
            for sha in revisions:
                self._verify(repository, sha, deadline=deadline)
            raw = self._git(
                repository, *DIFF_OPTIONS, "--raw", "-z", "--find-renames=100%", *revisions, "--", deadline=deadline,
            )
            changes, truncated = changed_files(raw, access=self.access)
            files = []
            for change in changes:
                if change.change == "renamed":
                    files.append(change)
                    continue
                try:
                    patch = self._git(
                        repository, *DIFF_OPTIONS, "--no-renames", "--unified=0", "--inter-hunk-context=0",
                        *revisions, "--", change.path, deadline=deadline,
                    )
                except GitOutputTooLarge:
                    truncated = True
                    continue
                file = with_hunks(change, patch, include_code=self.include_code)
                if file is None:
                    truncated = True
                    continue
                files.append(file)
                truncated |= file.truncated
            return result.model_copy(update={"status": "available", "files": tuple(files), "truncated": truncated})
        except (OSError, RuntimeError, subprocess.SubprocessError, ValueError, OverflowError):
            return result

    @classmethod
    def _verify(cls, repository: Path, sha: str, *, deadline: float | None = None) -> None:
        resolved = cls._git(repository, "rev-parse", "--verify", f"{sha}^{{commit}}", deadline=deadline)
        if resolved.strip() != sha.encode("ascii"):
            raise ValueError("Expected an exact commit")

    def _capture(self, relative: Path, occurred_at: datetime, revision: str) -> GitSnapshot:
        if occurred_at.tzinfo is None:
            raise ValueError("Git history requires a timezone-aware incident time")
        end = occurred_at.astimezone(UTC)
        start = end - self.lookback
        try:
            repository = self._repository(relative)
            if revision != "HEAD":
                self._verify(repository, revision)
            records = self._history(repository, start, end, revision)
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
        if (metadata / "objects" / "info" / "alternates").exists():
            raise ValueError("Expected a self-contained object store")
        return repository

    @staticmethod
    def _git(
        repository: Path, *args: str, deadline: float | None = None, max_bytes: int = MAX_DIFF_BYTES,
        allow_no_match: bool = False,
    ) -> bytes:
        env = {key: os.environ[key] for key in ("PATH", "SystemRoot", "WINDIR") if key in os.environ}
        env.update(
            GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
            GIT_OPTIONAL_LOCKS="0", GIT_ALLOW_PROTOCOL="", GIT_NO_LAZY_FETCH="1", LC_ALL="C",
        )
        command = [
            "git", "--no-pager", "--no-replace-objects",
            *([] if args[0] == "grep" else ["--literal-pathspecs"]),
            "-c", f"safe.directory={repository.as_posix()}", "-c", "core.hooksPath=" + os.devnull,
            f"--git-dir={repository / '.git'}", *args,
        ]
        if deadline is None:
            return subprocess.run(
                command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                timeout=GIT_TIMEOUT_SECONDS, check=True,
            ).stdout
        if monotonic() >= deadline:
            raise TimeoutError("Git command timed out")
        with subprocess.Popen(
            command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        ) as process:
            timer = Timer(max(0, deadline - monotonic()), process.kill)
            timer.start()
            try:
                output = process.stdout.read(max_bytes + 1)
                if len(output) > max_bytes:
                    process.kill()
                    raise GitOutputTooLarge()
                status = process.wait()
                if status and not (allow_no_match and status == 1 and not output):
                    raise ValueError("Git command failed")
                return output
            finally:
                timer.cancel()

    @classmethod
    def _history(cls, repository: Path, start: datetime, end: datetime, revision: str) -> list[bytes]:
        raw = cls._git(
            repository, "log", "--no-patch", "--no-notes", "--no-show-signature",
            "--no-decorate", "--no-color", "--encoding=UTF-8", "-z", "--format=%H%x09%ct%x09%<(512,trunc)%s",
            f"--since-as-filter=@{math.ceil(start.timestamp())}", f"--until=@{math.floor(end.timestamp())}",
            f"--max-count={MAX_COMMITS + 1}", revision, "--",
        )
        return raw.rstrip(b"\0").split(b"\0") if raw else []

    @staticmethod
    def _parse(record: bytes) -> GitEvidence:
        sha, timestamp, subject = record.decode("utf-8", errors="replace").split("\t", 2)
        title = " ".join("".join(c if c.isprintable() else " " for c in subject).split())
        if not title or SENSITIVE.search(title):
            title = OMITTED_SUBJECT
        return GitEvidence(
            commit_sha=sha, committed_at=datetime.fromtimestamp(int(timestamp), UTC), summary=title[:MAX_SUBJECT_CHARS],
        )
