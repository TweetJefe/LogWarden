import re
from pathlib import PurePosixPath
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from logwarden.evidence.code_access import CodeAccess
from logwarden.evidence.filters import SENSITIVE
from logwarden.evidence.items import CommitSha

MAX_FILES = 12
MAX_HUNKS = 16
MAX_PREVIEW_LINES = 8
SOURCE_EXTENSIONS = frozenset({
    ".py", ".pyi", ".pyw", ".java", ".kt", ".kts", ".scala", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx",
    ".mts", ".cts", ".go", ".rs", ".cs", ".cpp", ".c", ".h", ".rb", ".php", ".sql", ".swift",
})
HUNK = re.compile(rb"^@@ -(\d{1,10})(?:,(\d{1,10}))? \+(\d{1,10})(?:,(\d{1,10}))? @@")


class DiffHunk(BaseModel):
    model_config = ConfigDict(frozen=True)

    old_start: int
    removed: int
    new_start: int
    added: int
    preview: tuple[str, ...] = Field(default=(), exclude=True, repr=False)


class FileChange(BaseModel):
    model_config = ConfigDict(frozen=True)

    path: str
    change: Literal["added", "deleted", "modified", "renamed"]
    previous_path: str | None = None
    hunks: tuple[DiffHunk, ...] = ()
    truncated: bool = False


class DeploymentDiff(BaseModel):
    model_config = ConfigDict(frozen=True)

    base_sha: CommitSha
    target_sha: CommitSha
    base_deployed_at: AwareDatetime
    target_deployed_at: AwareDatetime
    status: Literal["available", "unavailable"]
    files: tuple[FileChange, ...] = ()
    truncated: bool = False


def source_path(raw: bytes) -> str | None:
    try:
        path = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if len(path) > 512 or not path.isprintable() or "\\" in path or ":" in path or SENSITIVE.search(path):
        return None
    if any(not part or part.startswith(".") for part in path.split("/")):
        return None
    if PurePosixPath(path).suffix.lower() not in SOURCE_EXTENSIONS or ".min." in path.lower():
        return None
    return path


def changed_files(raw: bytes, *, access: CodeAccess = CodeAccess()) -> tuple[list[FileChange], bool]:
    fields = iter(raw.rstrip(b"\0").split(b"\0") if raw else ())
    changes = []
    skipped = False
    for header in fields:
        old_mode, new_mode, _, _, status = header.removeprefix(b":").split()
        first = next(fields, b"")
        last = next(fields, b"") if status.startswith(b"R") else first
        if not first or not last:
            raise ValueError("Incomplete diff record")
        kind = {b"A": "added", b"M": "modified", b"D": "deleted", b"R100": "renamed"}.get(status)
        modes = {b"000000", b"100644", b"100755"}
        path = source_path(last)
        previous = source_path(first) if first != last else path
        if not kind or old_mode not in modes or new_mode not in modes or not path or not previous:
            skipped = True
            continue
        if not access.permits(path) or not access.permits(previous):
            skipped = True
            continue
        if len(changes) == MAX_FILES:
            return changes, True
        changes.append(FileChange(path=path, change=kind, previous_path=previous if last != first else None))
    return changes, skipped


def with_hunks(change: FileChange, patch: bytes, *, include_code: bool) -> FileChange | None:
    if b"\0" in patch or b"\nBinary files " in patch or b"\ndiff --git " in patch:
        return None
    lines = patch.split(b"\n")
    starts = [(i, match) for i, line in enumerate(lines) if (match := HUNK.match(line))]
    show = include_code and not SENSITIVE.search(patch.decode("utf-8", errors="replace"))
    hunks = []
    for index, (pos, header) in enumerate(starts[:MAX_HUNKS]):
        old, removed, new, added = header.groups()
        preview = []
        if show:
            end = starts[index + 1][0] if index + 1 < len(starts) else len(lines)
            for raw in lines[pos + 1:min(end, pos + 1 + MAX_PREVIEW_LINES)]:
                text = raw.decode("utf-8", errors="replace").rstrip("\r").expandtabs(4)
                if text.startswith(("+", "-")) and len(text) <= 180 and text.isprintable():
                    preview.append(text)
        hunks.append(DiffHunk(
            old_start=int(old), removed=int(removed or b"1"), new_start=int(new), added=int(added or b"1"),
            preview=tuple(preview),
        ))
    return change.model_copy(update={"hunks": tuple(hunks), "truncated": len(starts) > MAX_HUNKS})
