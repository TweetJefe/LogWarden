import json
from collections.abc import Iterator
from dataclasses import dataclass

from pydantic import ValidationError

from logwarden.logs.exceptions import LogParseError
from logwarden.logs.schemas import LogEntry


@dataclass(frozen=True)
class ParsedLogEntry:
    line_number: int
    entry: LogEntry
    raw_line: str


def parse_jsonl(text: str) -> Iterator[ParsedLogEntry]:
    """Validate JSONL lazily; fail at the first invalid nonblank line.

    Line numbers are one-based and include skipped blank lines. Newlines in
    messages must be escaped inside JSON strings. A single initial UTF-8 BOM
    is accepted. Error messages do not include raw log contents.
    """
    for line_number, line in enumerate(text.removeprefix("\ufeff").split("\n"), 1):
        if not line.strip():
            continue

        try:
            data = json.loads(line)
        except json.JSONDecodeError as exc:
            raise LogParseError(
                line_number, f"Invalid JSON at column {exc.colno}",
            ) from exc

        if not isinstance(data, dict):
            raise LogParseError(line_number, "Expected a JSON object")

        try:
            entry = LogEntry.model_validate(data)
        except ValidationError as exc:
            errors = exc.errors(include_url=False, include_context=False, include_input=False)
            details = "; ".join(
                f"{'.'.join(str(part) for part in error['loc'])}: {error['type']}"
                for error in errors
            )
            raise LogParseError(line_number, details) from exc

        yield ParsedLogEntry(line_number=line_number, entry=entry, raw_line=line.removesuffix("\r"))
