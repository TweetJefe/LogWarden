from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

from logwarden.logs.exceptions import LogSourceError
from logwarden.logs.parser import ParsedLogEntry, parse_jsonl


class FileLogSource:
    """Read JSONL files from a configured log directory."""

    def __init__(self, root: Path, max_bytes: int = 10 * 1024 * 1024):
        if max_bytes <= 0:
            raise ValueError("max_bytes must be positive")

        try:
            self.root = Path(root).resolve(strict=True)
            if not self.root.is_dir():
                raise LogSourceError("Log source root must be a directory")
        except (OSError, RuntimeError, ValueError) as exc:
            raise LogSourceError("Cannot access the log source directory") from exc
        self.max_bytes = max_bytes

    @contextmanager
    def open_log(self, relative_path: str | Path) -> Iterator[BinaryIO]:
        path = Path(relative_path)
        if path.anchor:
            raise LogSourceError("Log path must be relative")

        try:
            resolved = (self.root / path).resolve()
            if not resolved.is_relative_to(self.root):
                raise LogSourceError("Log path is outside the source directory")
            if not resolved.is_file():
                raise LogSourceError("Log path must refer to an existing regular file")
            with resolved.open("rb") as stream:
                yield stream
        except (OSError, RuntimeError, ValueError) as exc:
            raise LogSourceError("Cannot read the log file") from exc

    def read(self, relative_path: str | Path) -> Iterator[ParsedLogEntry]:
        with self.open_log(relative_path) as stream:
            content = stream.read(self.max_bytes + 1)

        if len(content) > self.max_bytes:
            raise LogSourceError("Log file exceeds the configured size limit")
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise LogSourceError("Log file must use UTF-8") from exc

        yield from parse_jsonl(text)
