from datetime import UTC, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from logwarden.detection.engine import evaluate
from logwarden.detection.models import DetectionRule
from logwarden.logs.enums import LogLevel
from logwarden.logs.schemas import LogEntry

START = datetime(2026, 1, 1, tzinfo=UTC)
NOW = START + timedelta(days=1)


def rule(**overrides):
    data = {
        "id": uuid4(), "service_id": uuid4(), "name": "Server errors", "status_code": 500,
        "threshold": 2, "window_seconds": 60, "dedup_window_seconds": 300,
        "is_enabled": True, "matched_at": [],
    }
    return DetectionRule(**{**data, **overrides})


def entry(seconds=0, status_code=500, level="ERROR"):
    return LogEntry(
        timestamp=START + timedelta(seconds=seconds), service_name="payments", level=level,
        message="completed in 500 ms", status_code=status_code,
    )


@pytest.mark.parametrize("value", [None, "invalid", 500.5, True, 599, 200])
def test_http_rule_uses_only_the_matching_status_field(value):
    assert not evaluate(rule(threshold=1), [entry(status_code=value)], NOW)


def test_level_and_status_are_combined():
    combined = rule(level=LogLevel.ERROR)
    batch = [entry(0, 504), entry(1, 500, "INFO"), entry(2, "500")]
    assert not evaluate(combined, batch, NOW)
    assert len(evaluate(combined, [entry(3)], NOW)) == 1
    assert len(evaluate(rule(level=LogLevel.ERROR, status_code=None), batch, NOW)) == 1
    assert not evaluate(rule(is_enabled=False), batch, NOW)


def test_window_excludes_exact_left_boundary_and_rearms_after_quiet_period():
    current = rule()
    assert not evaluate(current, [entry(0), entry(60)], NOW)
    events = evaluate(current, [entry(119), entry(119), entry(119), entry(180), entry(181)], NOW)
    assert [event.triggered_at for event in events] == [
        START + timedelta(seconds=119), START + timedelta(seconds=181),
    ]
    assert len(current.matched_at) == current.threshold


def test_out_of_order_matches_and_late_record():
    current = rule(threshold=3)
    assert not evaluate(current, [entry(90), entry(60)], NOW)
    assert not evaluate(current, [entry(30)], NOW)
    event, = evaluate(current, [entry(40)], NOW)
    assert event.triggered_at == START + timedelta(seconds=90)
    assert current.matched_at == sorted(current.matched_at)


def test_large_batch_is_bounded_and_future_timestamp_does_not_block_detection():
    current = rule(threshold=11)
    assert not evaluate(current, [entry(999999)] + [entry()] * 10, NOW)
    events = evaluate(current, [entry(1)] * 1000, NOW)
    assert len(events) == 1
    assert current.matched_at == [START + timedelta(seconds=1)] * 11


@pytest.mark.parametrize("month, day", [(3, 29), (10, 25)])
def test_late_match_across_clock_change(month, day):
    local = ZoneInfo("Europe/Madrid")
    transition = datetime(2026, month, day, 1, tzinfo=UTC)
    first, late, last = [transition + timedelta(seconds=delta) for delta in (-10, -1, 5)]
    saved = [first.astimezone(local), last.astimezone(local)]
    current = rule(threshold=3, matched_at=saved)
    record = entry().model_copy(update={"timestamp": late})
    event, = evaluate(current, [record], last)
    assert event.triggered_at == last
    assert current.matched_at == [first, late, last]


def test_dedup_window_rolls_forward_per_crossing_and_excludes_boundary():
    current = rule(threshold=1, window_seconds=1, dedup_window_seconds=300)
    first, second = evaluate(current, [entry(0), entry(299)], NOW)
    third, fourth = evaluate(current, [entry(598), entry(898)], NOW)
    assert first.group_id == second.group_id == third.group_id
    assert fourth.group_id != third.group_id
    assert current.last_group_id == fourth.group_id
    assert current.last_triggered_at == fourth.triggered_at


def test_zero_dedup_window_keeps_separate_crossings():
    current = rule(threshold=1, window_seconds=2, dedup_window_seconds=0)
    first, second = evaluate(current, [entry(0), entry(1), entry(3)], NOW)
    assert first.group_id != second.group_id
    assert first.dedup_window_seconds == second.dedup_window_seconds == 0


def test_matching_lines_without_another_crossing_do_not_extend_group():
    current = rule(threshold=1, window_seconds=5, dedup_window_seconds=10)
    first, second = evaluate(current, [entry(0), entry(4), entry(8), entry(13)], NOW)
    assert first.group_id != second.group_id
