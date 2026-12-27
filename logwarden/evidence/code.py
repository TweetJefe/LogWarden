import re
from collections import defaultdict
from collections.abc import Callable
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from logwarden.evidence.code_access import CodeAccess
from logwarden.evidence.filters import SENSITIVE
from logwarden.evidence.git_diff import DeploymentDiff, source_path
from logwarden.evidence.items import CommitSha
from logwarden.evidence.stack_trace import StackFrame, StackTrace

CONTEXT_RADIUS = 3
MAX_LOCATIONS = 8
MAX_BLOBS = 12
MAX_LINE_CHARS = 200
OBJECT_ID = re.compile(rb"(?:[a-f0-9]{40}|[a-f0-9]{64})")


class CodeLocation(BaseModel):
    model_config = ConfigDict(frozen=True)

    path: str
    line_number: int
    start_line: int
    end_line: int
    log_line_numbers: tuple[int, ...]
    changed_in_deployment: bool | None = None
    preview: tuple[str, ...] = Field(default=(), exclude=True, repr=False)


class CodeContext(BaseModel):
    model_config = ConfigDict(frozen=True)

    commit_sha: CommitSha
    deployed_at: AwareDatetime
    status: Literal["available", "unavailable"]
    locations: tuple[CodeLocation, ...] = ()
    truncated: bool = False


def frame_hint(frame: StackFrame, language: str) -> str | None:
    if frame.dependency:
        return None
    hint = frame.file_path
    if language == "jvm" and frame.function and "/" not in hint:
        package = frame.function.rsplit(".", 2)
        if len(package) == 3:
            hint = package[0].replace(".", "/") + "/" + hint
    return source_path(hint.encode("utf-8"))


def source_blob(header: bytes, raw: bytes) -> tuple[str, str] | None:
    mode, kind, oid = header.split()
    if mode not in (b"100644", b"100755") or kind != b"blob" or not OBJECT_ID.fullmatch(oid):
        return None
    path = source_path(raw)
    if not path or {"node_modules", "site-packages", "dist-packages", "venv"}.intersection(path.split("/")):
        return None
    return path, oid.decode("ascii")


def _match_paths(tree: bytes, hints: set[str]) -> dict[str, tuple[str, str]]:
    names = defaultdict(set)
    for hint in hints:
        names[hint.rsplit("/", 1)[-1]].add(hint.count("/") + 1)
    matches = {}
    exact = {}
    for record in tree.split(b"\0"):
        if not record:
            continue
        header, raw = record.split(b"\t", 1)
        path = raw.decode("utf-8", errors="replace")
        depths = names.get(path.rsplit("/", 1)[-1])
        if not depths:
            continue
        candidate = source_blob(header, raw)
        if "/" in path and path in hints:
            exact[path] = candidate
        parts = path.split("/")
        for depth in depths:
            if depth <= len(parts):
                hint = "/".join(parts[-depth:])
                if hint in hints:
                    matches[hint] = None if hint in matches else candidate
    return {hint: match for hint, match in (matches | exact).items() if match is not None}


def _changed(diff: DeploymentDiff | None, path: str, line: int) -> bool | None:
    if diff is None or diff.status != "available":
        return None
    for file in diff.files:
        if file.path == path:
            if any(h.new_start <= line < h.new_start + h.added for h in file.hunks):
                return True
            return None if file.truncated else False
    return None if diff.truncated else False


def source_lines(raw: bytes) -> list[str]:
    if not raw or b"\0" in raw or b"-----BEGIN " in raw:
        return []
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return []
    if text.startswith("version https://git-lfs.github.com/spec/"):
        return []
    return text.removesuffix("\n").split("\n")


def source_window(lines: list[str], start: int, end: int) -> tuple[str, ...]:
    window = tuple(line.removesuffix("\r").expandtabs(4) for line in lines[start - 1:end])
    if all(len(line) <= MAX_LINE_CHARS and line.isprintable() and not SENSITIVE.search(line) for line in window):
        return window
    return ()


def collect_code(
    tree: bytes, traces: tuple[StackTrace, ...], read_blob: Callable[[str], bytes | None],
    *, diff: DeploymentDiff | None, include_code: bool, access: CodeAccess = CodeAccess(),
) -> tuple[tuple[CodeLocation, ...], bool]:
    requests = []
    for trace in traces:
        frames = reversed(trace.frames) if trace.language == "python" else trace.frames
        for frame in frames:
            hint = frame_hint(frame, trace.language)
            if hint:
                requests.append((hint, frame.line_number, trace.log_line_number))
    matches = _match_paths(tree, {hint for hint, _, _ in requests})
    targets = defaultdict(set)
    for hint, number, log_line in requests:
        if hint in matches:
            path, oid = matches[hint]
            if access.permits(path):
                targets[path, oid, number].add(log_line)

    locations = []
    cache = {}
    truncated = any(trace.truncated for trace in traces)
    for (path, oid, number), log_lines in targets.items():
        if len(locations) >= MAX_LOCATIONS:
            truncated = True
            break
        if oid not in cache:
            if len(cache) >= MAX_BLOBS:
                truncated = True
                continue
            raw = read_blob(oid)
            if raw is None:
                truncated = True
            cache[oid] = source_lines(raw) if raw else []
        lines = cache[oid]
        if not 1 <= number <= len(lines):
            continue
        start = max(1, number - CONTEXT_RADIUS)
        end = min(len(lines), number + CONTEXT_RADIUS)
        preview = source_window(lines, start, end) if include_code else ()
        locations.append(CodeLocation(
            path=path, line_number=number, start_line=start, end_line=end, log_line_numbers=tuple(sorted(log_lines)),
            changed_in_deployment=_changed(diff, path, number), preview=preview,
        ))
    return tuple(locations), truncated
