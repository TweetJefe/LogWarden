import re
from collections.abc import Iterable

from logwarden.evidence.filters import SENSITIVE
from logwarden.evidence.items import ApiEvidence
from logwarden.logs.schemas import LogEntry

HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
IDENTIFIER = re.compile(r"[0-9]+|[0-9a-f]{16,64}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
SEGMENT = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,63}|\{[A-Za-z_][A-Za-z0-9_]{0,63}\}")


def normalize_route(value: str) -> str | None:
    route = value.partition("?")[0].partition("#")[0]
    if not route.startswith("/") or "//" in route or len(route) > 512 or SENSITIVE.search(route):
        return None
    if route == "/":
        return route
    parts = []
    for part in route.rstrip("/").split("/")[1:]:
        if IDENTIFIER.fullmatch(part):
            parts.append("{id}")
        elif SEGMENT.fullmatch(part):
            parts.append(part)
        else:
            return None
    normalized = "/" + "/".join(parts)
    return normalized if len(normalized) <= 512 else None


def api_error(entry: LogEntry, line_number: int) -> ApiEvidence | None:
    if entry.status_code is None or entry.status_code < 400 or not entry.method or not entry.route:
        return None
    method = entry.method.strip().upper()
    route = normalize_route(entry.route)
    if method not in HTTP_METHODS or route is None or SENSITIVE.search(entry.message):
        return None
    return ApiEvidence(
        request_id=f"line-{line_number}", line_number=line_number, timestamp=entry.timestamp,
        method=method, route=route, status_code=entry.status_code,
    )


def group_api_errors(rows: Iterable[ApiEvidence]) -> list[list[ApiEvidence]]:
    groups: dict[tuple[str, str, int], list[ApiEvidence]] = {}
    for row in rows:
        key = (row.method, row.route, row.status_code)
        groups.setdefault(key, []).append(row)
    return sorted(groups.values(), key=lambda group: (
        group[0].status_code < 500, -len(group), group[0].method, group[0].route, group[0].status_code,
    ))
