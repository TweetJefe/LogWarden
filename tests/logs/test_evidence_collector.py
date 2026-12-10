import json
from datetime import datetime, timezone

from logwarden.evidence.collector import MAX_LINES, MAX_RAW_BYTES, select_lines
from logwarden.logs.parser import parse_jsonl

CENTER = datetime(2026, 1, 2, 12, tzinfo=timezone.utc)


def line(timestamp="12:00:00", service="payments", message="timeout"):
    return json.dumps({
        "timestamp": f"2026-01-02T{timestamp}Z", "service_name": service,
        "message": message, "level": "ERROR", "extra_from_source": 42,
    }, ensure_ascii=False)


def test_selects_both_window_edges_and_keeps_source_text_and_numbers():
    first = line("12:05:00")
    last = line("11:55:00")
    text = "\r\n".join([first, "", line("12:05:01"), line(service="other"), last])
    count, lines = select_lines(parse_jsonl(text), "payments", CENTER)

    assert count == 2
    assert [(item.line_number, item.raw_line) for item in lines] == [(1, first), (5, last)]


def test_selects_nearest_then_breaks_ties_by_line_number():
    text = "\n".join([line("11:56:00")] + [line()] * (MAX_LINES + 1))
    count, lines = select_lines(parse_jsonl(text), "payments", CENTER)
    assert count == MAX_LINES + 2
    assert [item.line_number for item in lines] == list(range(2, MAX_LINES + 2))


def test_oversize_utf8_line_does_not_hide_smaller_rows():
    text = line(message="ж" * (MAX_RAW_BYTES // 2)) + "\n" + line()
    count, lines = select_lines(parse_jsonl(text), "payments", CENTER)
    assert count == 2
    assert [item.line_number for item in lines] == [2]


def test_empty_window_has_zero_matches():
    assert select_lines(parse_jsonl(line("12:10:00")), "payments", CENTER) == (0, [])
