import re
from collections import deque
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from logwarden.evidence.filters import SENSITIVE
from logwarden.logs.schemas import LogEntry

MAX_FRAMES = 32
MAX_FRAME_CHARS = 2048
NUMBER = r"[1-9][0-9]{0,8}"
PYTHON = re.compile(
    rf'File "(?P<path>[^"]+\.pyw?)", line (?P<line>{NUMBER})(?:, in (?P<function>[\w.]+|<\w+>))?'
)
JVM = re.compile(
    r"at (?:[^()\s]{1,160}/)?(?P<function>[\w$<>.]+)"
    rf"\((?P<path>[^()]+\.(?:java|kt|scala)):(?P<line>{NUMBER})\)(?:\s+~?\[[^\]]+\])?"
)
NODE = re.compile(
    rf"(?P<path>.+\.[cm]?[jt]sx?):(?P<line>{NUMBER}):(?P<column>{NUMBER})"
)
NODE_FUNCTION = re.compile(r"(?:async |new )?([\w$.<>]+)(?: \[as [\w$]+\])?")
EXCEPTION = re.compile(
    r"(?:Caused by: )?((?:[\w$]+\.)*[\w$]*(?:Error|Exception|Failure|Interrupt|Exit|Throwable))(?=:|$)"
)
PATH_PART = re.compile(r"[\w.@$+-][\w.@$+ -]*")

Language = Literal["python", "jvm", "javascript", "typescript"]


class StackFrame(BaseModel):
    model_config = ConfigDict(frozen=True)

    file_path: str
    line_number: int = Field(gt=0)
    function: str | None = None
    column_number: int | None = Field(default=None, gt=0)
    dependency: bool = Field(default=False, exclude=True)


class StackTrace(BaseModel):
    model_config = ConfigDict(frozen=True)

    log_line_number: int = Field(gt=0)
    language: Language
    exception_type: str | None = None
    frames: tuple[StackFrame, ...] = Field(min_length=1, max_length=MAX_FRAMES)
    truncated: bool = False


def _path_hint(raw: str) -> str | None:
    path = raw.replace("\\", "/")
    if path.startswith("file:///"):
        path = path.removeprefix("file://")
    prefix = re.match(r"^/?[A-Za-z]:/|^/", path)
    if prefix:
        path = path[prefix.end():]
    path = path.removeprefix("./")
    parts = path.split("/")
    if any(part.endswith((".", " ")) or part.casefold() == ".git" or not PATH_PART.fullmatch(part) for part in parts):
        return None
    hint = parts[-1] if prefix else path
    return hint if len(hint) <= 512 else None


def _frame(line: str) -> tuple[Language, StackFrame] | None:
    function = None
    column = None
    language: Language
    if line.startswith('File "'):
        match = PYTHON.fullmatch(line)
        if not match:
            return None
        language = "python"
        function = match["function"]
    elif line.startswith("at "):
        match = JVM.fullmatch(line)
        if match:
            language = "jvm"
            function = match["function"]
        else:
            location = line[3:].removeprefix("async ")
            if location.endswith(")"):
                name, separator, location = location[:-1].partition(" (")
                method = NODE_FUNCTION.fullmatch(name)
                if not separator or not method:
                    return None
                function = method[1]
            match = NODE.fullmatch(location)
            if not match:
                return None
            language = "typescript" if match["path"].endswith(("ts", "tsx")) else "javascript"
            column = int(match["column"])
    else:
        return None
    path = _path_hint(match["path"])
    if path is None or (function and len(function) > 256) or SENSITIVE.search(line):
        return None
    parts = match["path"].replace("\\", "/").casefold().split("/")
    dependency = any(part in {"node_modules", "site-packages", "dist-packages", ".venv", "venv"} for part in parts)
    return language, StackFrame(
        dependency=dependency,
        file_path=path, line_number=int(match["line"]), function=function, column_number=column,
    )


def parse_stack_trace(text: str, log_line_number: int) -> StackTrace | None:
    frames: deque[StackFrame] = deque(maxlen=MAX_FRAMES)
    language: Language | None = None
    exception_type = None
    truncated = False
    for raw in text.splitlines():
        line = raw.strip()
        if len(line) > MAX_FRAME_CHARS:
            continue
        error = EXCEPTION.match(line)
        if error and len(error[1]) <= 256 and not SENSITIVE.search(error[1]):
            exception_type = error[1]
        parsed = _frame(line)
        if parsed is None:
            continue
        kind, frame = parsed
        if language is None:
            language = kind
        if kind != language and {kind, language} != {"javascript", "typescript"}:
            continue
        if len(frames) == MAX_FRAMES:
            truncated = True
            if language != "python":
                continue
        frames.append(frame)
    if language is None:
        return None
    return StackTrace(
        log_line_number=log_line_number, language=language, exception_type=exception_type,
        frames=tuple(frames), truncated=truncated,
    )


def stack_trace(entry: LogEntry, line_number: int) -> StackTrace | None:
    if entry.stack_trace:
        trace = parse_stack_trace(entry.stack_trace, line_number)
        if trace is not None:
            return trace
    return parse_stack_trace(entry.message, line_number)
