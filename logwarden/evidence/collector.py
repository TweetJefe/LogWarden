from collections.abc import Iterable
from datetime import datetime, timedelta

from logwarden.evidence.schemas import EvidenceLine
from logwarden.logs.parser import ParsedLogEntry

WINDOW_RADIUS = timedelta(minutes=5)
MAX_LINES = 100
MAX_RAW_BYTES = 256 * 1024


def select_lines(
    entries: Iterable[ParsedLogEntry], service_name: str, occurred_at: datetime,
) -> tuple[int, list[EvidenceLine]]:
    """Prefer nearby entries, break ties by source line and return them in file order."""
    candidates = []
    for item in entries:
        distance = abs(item.entry.timestamp - occurred_at)
        if item.entry.service_name == service_name and distance <= WINDOW_RADIUS:
            candidates.append((distance, item.line_number, item.raw_line))

    remaining = MAX_RAW_BYTES
    lines = []
    for _, number, raw in sorted(candidates):
        size = len(raw.encode("utf-8"))
        if size <= remaining:
            lines.append(EvidenceLine(line_number=number, raw_line=raw))
            remaining -= size
            if len(lines) == MAX_LINES:
                break
    lines.sort(key=lambda line: line.line_number)
    return len(candidates), lines
