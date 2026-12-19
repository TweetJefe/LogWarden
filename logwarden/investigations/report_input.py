import json
import re
from datetime import datetime

from logwarden.evidence.items import MAX_MESSAGE_CHARS, LogEvidence
from logwarden.evidence.schemas import EvidenceResponse
from logwarden.investigations.state import PromptLine
from logwarden.logs.schemas import LogEntry

MAX_LINES = 20
MAX_PAYLOAD_BYTES = 8192
PRIORITY = {"CRITICAL": 0, "ERROR": 1, "WARNING": 2, "INFO": 3, "DEBUG": 4}


SENSITIVE = re.compile(
    r"authorization|proxy-authorization|cookie|bearer\s+|basic\s+[A-Za-z0-9+/=]+|"
    r"pass(?:word|wd|phrase)|\bpwd\b|(?:api|access|private|secret|signing)[_ -]?key|"
    r"token|secret|credential|session[_ -]?id|\b(?:key|pin)\s*[:=]|-----BEGIN .*?PRIVATE KEY-----|"
    r"\b[a-z][a-z0-9+.-]{0,20}://[^\s/]+@|\bsk-[\w-]{8,}|\bgh[pousr]_[\w]+|github_pat_|"
    r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\beyJ[\w-]+\.[\w-]+\.[\w-]+",
    re.IGNORECASE,
)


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


def prepare_evidence(snapshot: EvidenceResponse) -> tuple[LogEvidence, ...]:
    candidates = []
    for line in snapshot.lines:
        entry = LogEntry.model_validate_json(line.raw_line)
        if SENSITIVE.search(entry.message):
            continue
        candidates.append(LogEvidence(
            line_number=line.line_number, timestamp=entry.timestamp,
            level=entry.level, status_code=entry.status_code, message=entry.message[:MAX_MESSAGE_CHARS],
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
