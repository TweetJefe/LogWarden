import json
import re

from logwarden.evidence.schemas import EvidenceResponse
from logwarden.investigations.state import PromptLine
from logwarden.logs.schemas import LogEntry

MAX_LINES = 20
MAX_MESSAGE_CHARS = 600
MAX_PAYLOAD_BYTES = 8192
PRIORITY = {"CRITICAL": 0, "ERROR": 1, "WARNING": 2}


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


def prepare_lines(snapshot: EvidenceResponse) -> list[PromptLine]:
    candidates = []
    for line in snapshot.lines:
        entry = LogEntry.model_validate_json(line.raw_line)
        if SENSITIVE.search(entry.message):
            continue
        candidates.append(PromptLine(
            line_number=line.line_number, timestamp=entry.timestamp.isoformat(),
            level=entry.level.value, message=entry.message[:MAX_MESSAGE_CHARS],
        ))
    candidates.sort(key=lambda row: (PRIORITY.get(row["level"], 3), row["line_number"]))
    selected = []
    used_bytes = 2  # JSON array brackets
    for row in candidates:
        size = len(encode_lines([row]).encode("utf-8")) - 2 + bool(selected)
        if used_bytes + size <= MAX_PAYLOAD_BYTES:
            selected.append(row)
            used_bytes += size
            if len(selected) == MAX_LINES:
                break
    return sorted(selected, key=lambda row: row["line_number"])
