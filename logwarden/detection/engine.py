from bisect import insort
from collections import deque
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from logwarden.detection.models import Detection, DetectionRule
from logwarden.detection.repository import RuleRepository
from logwarden.logs.schemas import LogEntry

MAX_CLOCK_SKEW = timedelta(minutes=5)


def assign_group(rule: DetectionRule, triggered_at: datetime) -> UUID:
    previous = rule.last_triggered_at
    if previous is not None and rule.last_group_id is not None:
        gap = triggered_at - previous.astimezone(UTC)
        if timedelta(0) <= gap < timedelta(seconds=rule.dedup_window_seconds):
            rule.last_triggered_at = triggered_at
            return rule.last_group_id
    rule.last_group_id = uuid4()
    rule.last_triggered_at = triggered_at
    return rule.last_group_id


def evaluate(rule: DetectionRule, entries: list[LogEntry], now: datetime) -> list[Detection]:
    if not rule.is_enabled:
        return []

    latest_allowed = now + MAX_CLOCK_SKEW
    matches = []
    for entry in entries:
        if rule.level is not None and rule.level != entry.level:
            continue
        if rule.status_code is not None and rule.status_code != entry.status_code:
            continue
        try:
            timestamp = entry.timestamp.astimezone(UTC)
        except OverflowError:
            continue
        if timestamp <= latest_allowed:
            matches.append(timestamp)

    if not matches:
        return []

    recent = deque(value.astimezone(UTC) for value in rule.matched_at)
    window = timedelta(seconds=rule.window_seconds)
    detections = []
    for timestamp in sorted(matches):
        end = max(timestamp, recent[-1]) if recent else timestamp
        if end - timestamp >= window:
            continue
        while recent and end - recent[0] >= window:
            recent.popleft()
        was_active = len(recent) >= rule.threshold
        if not recent or timestamp >= recent[-1]:
            recent.append(timestamp)
        else:
            insort(recent, timestamp)
        if len(recent) > rule.threshold:
            recent.popleft()
        if not was_active and len(recent) == rule.threshold:
            detections.append(Detection(
                service_id=rule.service_id,
                rule_id=rule.id,
                group_id=assign_group(rule, end),
                dedup_window_seconds=rule.dedup_window_seconds,
                rule_name=rule.name,
                level=rule.level,
                status_code=rule.status_code,
                threshold=rule.threshold,
                window_seconds=rule.window_seconds,
                triggered_at=end,
            ))

    rule.matched_at = list(recent)
    return detections


async def detect(session: AsyncSession, service_id: UUID, entries: list[LogEntry], now: datetime) -> list[Detection]:
    events = []
    if entries:
        for rule in await RuleRepository(session).enabled(service_id):
            events.extend(evaluate(rule, entries, now))
        session.add_all(events)
    return events
