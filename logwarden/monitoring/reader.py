import os
from collections.abc import Iterator
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import BinaryIO

from logwarden.logs.exceptions import LogParseError, LogSourceError
from logwarden.logs.parser import ParsedLogEntry, parse_jsonl
from logwarden.logs.schemas import LogEntry
from logwarden.logs.sources import FileLogSource

MAX_BATCH_BYTES = 1024 * 1024
MAX_LINE_BYTES = 128 * 1024
MAX_LINES = 1000
ANCHOR_BYTES = 256


@dataclass(frozen=True)
class Position:
    file_key: str
    offset: int
    anchor: str
    discarding: bool


@dataclass(frozen=True)
class LogBatch:
    position: Position
    entries: list[LogEntry]
    invalid_lines: int


def _tail(stream: BinaryIO, offset: int) -> bytes:
    size = min(offset, ANCHOR_BYTES)
    stream.seek(offset - size)
    data = stream.read(size)
    if len(data) != size:
        raise LogSourceError("Log changed while reading")
    return data


def _parse(data: bytes) -> ParsedLogEntry | None:
    try:
        return next(parse_jsonl(data.decode("utf-8")), None)
    except (ValueError, RecursionError, OverflowError) as exc:
        raise LogParseError(1, "Invalid JSONL record") from exc


def read_trigger_log(root: Path, path: Path, offset: int, anchor: str) -> Iterator[ParsedLogEntry]:
    source = FileLogSource(root)
    size = min(offset, source.max_bytes)
    remaining = offset - size
    first_line = 1
    partial = False
    with source.open_log(path) as stream:
        if os.fstat(stream.fileno()).st_size < offset:
            raise LogSourceError("The monitored log was truncated before evidence could be captured")
        while remaining:
            block = stream.read(min(remaining, MAX_BATCH_BYTES))
            if not block:
                raise LogSourceError("Log changed while reading")
            remaining -= len(block)
            first_line += block.count(b"\n")
            partial = not block.endswith(b"\n")
        content = stream.read(size)
    if len(content) != size or sha256(content[-ANCHOR_BYTES:]).hexdigest() != anchor:
        raise LogSourceError("The monitored log changed before evidence could be captured")

    for number, line in enumerate(BytesIO(content), first_line):
        if partial and number == first_line:
            continue
        if not line.endswith(b"\n") or len(line) - 1 > MAX_LINE_BYTES:
            continue
        try:
            record = _parse(line[:-1])
        except LogParseError:
            continue
        if record is not None:
            yield ParsedLogEntry(line_number=number, entry=record.entry, raw_line=record.raw_line)


def read_batch(root: Path, path: str, name: str, previous: Position | None) -> LogBatch:
    with FileLogSource(root).open_log(path) as stream:
        info = os.fstat(stream.fileno())
        key = f"{info.st_dev}:{info.st_ino}"
        if previous is None:
            tail = _tail(stream, info.st_size)
            partial = bool(tail) and not tail.endswith(b"\n")
            return LogBatch(Position(key, info.st_size, sha256(tail).hexdigest(), partial), [], 0)

        offset = 0
        discarding = False
        tail = b""
        if key == previous.file_key and info.st_size >= previous.offset:
            candidate = _tail(stream, previous.offset)
            if sha256(candidate).hexdigest() == previous.anchor:
                offset, discarding, tail = previous.offset, previous.discarding, candidate

        stream.seek(offset)
        chunk = stream.read(MAX_BATCH_BYTES)
        entries = []
        invalid = 0
        start = 0
        for _ in range(MAX_LINES):
            end = chunk.find(b"\n", start)
            if end < 0:
                if not discarding and len(chunk) - start > MAX_LINE_BYTES:
                    invalid += 1
                    discarding = True
                if discarding:
                    start = len(chunk)
                break
            if discarding:
                discarding = False
            elif end - start > MAX_LINE_BYTES:
                invalid += 1
            else:
                try:
                    record = _parse(chunk[start:end])
                except LogParseError:
                    invalid += 1
                else:
                    if record is not None and record.entry.service_name == name:
                        entries.append(record.entry)
            start = end + 1

        offset += start
        tail = (tail + chunk[max(0, start - ANCHOR_BYTES):start])[-ANCHOR_BYTES:]
        if _tail(stream, offset) != tail:
            raise LogSourceError("Log changed while reading")
        position = Position(key, offset, sha256(tail).hexdigest(), discarding)
        return LogBatch(position, entries, invalid)
