import json
from datetime import datetime

from logwarden.evidence.filters import SENSITIVE
from logwarden.evidence.items import MAX_MESSAGE_CHARS, LogEvidence
from logwarden.evidence.schemas import EvidenceResponse
from logwarden.evidence.stack_trace import parse_stack_trace
from logwarden.investigations.state import PromptLine
from logwarden.logs.schemas import LogEntry

MAX_LINES = 20
MAX_PAYLOAD_BYTES = 8192
PRIORITY = {"CRITICAL": 0, "ERROR": 1, "WARNING": 2, "INFO": 3, "DEBUG": 4}


def encode_lines(lines: list[PromptLine]) -> str:
    return json.dumps(lines, ensure_ascii=False, separators=(",", ":"))


def prompt_line(item: LogEvidence) -> PromptLine:
    line = PromptLine(
        line_number=item.line_number, timestamp=item.timestamp.isoformat(),
        level=item.level.value, message=item.message,
    )
    if item.status_code is not None:
        line["status_code"] = item.status_code
    return line


def priority(row: LogEvidence) -> int:
    severity = PRIORITY[row.level]
    if row.status_code is not None and row.status_code >= 500:
        return min(severity, PRIORITY["ERROR"])
    return severity


def prioritize(rows: list[LogEvidence], center: datetime) -> list[LogEvidence]:
    nearest = sorted(rows, key=lambda row: (abs(row.timestamp - center), row.line_number))
    ranked = []
    seen = set()
    for row in nearest:
        signature = (row.level, row.status_code, row.message)
        severity = priority(row)
        rank = (severity > PRIORITY["WARNING"], signature in seen, severity)
        ranked.append((rank, row))
        seen.add(signature)
    return [row for _, row in sorted(ranked, key=lambda pair: pair[0])]


def compact_message(message: str, line_number: int) -> str:
    trace = parse_stack_trace(message, line_number)
    if trace is None:
        return message[:MAX_MESSAGE_CHARS]
    title = message.splitlines()[0].strip()
    if title.startswith(("Traceback (", 'File "', "at ")):
        title = ""
    if trace.exception_type and trace.exception_type not in title:
        title = f"{title[:200]} {trace.exception_type}".strip()
    frames = trace.frames[-3:] if trace.language == "python" else trace.frames[:3]
    locations = []
    for frame in frames:
        filename = frame.file_path.rsplit("/", 1)[-1]
        method = f" in {frame.function}" if frame.function else ""
        locations.append(f"{filename}:{frame.line_number}{method}")
    return f"{title[:256]} [stack: {', '.join(locations)}]".strip()[:MAX_MESSAGE_CHARS]


def prepare_evidence(snapshot: EvidenceResponse) -> tuple[LogEvidence, ...]:
    candidates = []
    for line in snapshot.lines:
        entry = LogEntry.model_validate_json(line.raw_line)
        if SENSITIVE.search(entry.message):
            continue
        candidates.append(LogEvidence(
            line_number=line.line_number, timestamp=entry.timestamp,
            level=entry.level, status_code=entry.status_code, message=compact_message(entry.message, line.line_number),
        ))
    center = snapshot.window_start + (snapshot.window_end - snapshot.window_start) / 2
    selected = []
    used_bytes = 2
    for row in prioritize(candidates, center):
        size = len(encode_lines([prompt_line(row)]).encode("utf-8")) - 2 + bool(selected)
        if used_bytes + size <= MAX_PAYLOAD_BYTES:
            selected.append(row)
            used_bytes += size
            if len(selected) == MAX_LINES:
                break
    return tuple(sorted(selected, key=lambda row: row.line_number))


def prepare_lines(snapshot: EvidenceResponse) -> list[PromptLine]:
    return [prompt_line(item) for item in prepare_evidence(snapshot)]
