import json

import pytest

from logwarden.logs.exceptions import LogSourceError
from logwarden.monitoring import reader
from logwarden.monitoring.reader import read_batch


def record(message="timeout", service="payments"):
    return json.dumps({
        "timestamp": "2026-12-19T13:05:00Z", "service_name": service,
        "message": message, "level": "ERROR",
    }, ensure_ascii=False).encode() + b"\n"


def append(path, data):
    with path.open("ab") as stream:
        stream.write(data)


def poll(path, previous=None):
    return read_batch(path.parent, path.name, "payments", previous)


def test_tail_then_append_split_utf8_and_crlf(tmp_path):
    path = tmp_path / "app.jsonl"
    path.write_bytes(record("history") + b"unfinished")
    initial = poll(path)
    assert not initial.entries and initial.position.offset == path.stat().st_size
    line = record("\u20ac").replace(b"\n", b"\r\n")
    split = line.index(b"\xe2") + 1
    append(path, b" history\n" + line[:split])
    partial = poll(path, initial.position)
    assert not partial.entries and partial.invalid_lines == 0
    assert partial.position.offset == path.stat().st_size - split
    append(path, line[split:])
    batch = poll(path, partial.position)
    assert [entry.message for entry in batch.entries] == ["\u20ac"]
    assert batch.position.offset == path.stat().st_size
    assert not poll(path, batch.position).entries


def test_bad_records_are_skipped_individually(tmp_path):
    path = tmp_path / "app.jsonl"
    path.touch()
    initial = poll(path)
    append(path, b"\xef\xbb\xbf" + record() + b"\n{\n\xff\n[]\n" + record(service="other") + record("ok"))
    batch = poll(path, initial.position)
    assert [entry.message for entry in batch.entries] == ["timeout", "ok"]
    assert batch.invalid_lines == 3
    assert poll(path, batch.position).invalid_lines == 0


@pytest.mark.parametrize("rotate", [True, False])
@pytest.mark.parametrize("larger", [True, False])
def test_rotation_and_truncation(tmp_path, rotate, larger):
    path = tmp_path / "app.jsonl"
    path.write_bytes(record("previous"))
    previous = poll(path).position
    if rotate:
        path.rename(tmp_path / "old.jsonl")
    message = "longer than previous" if larger else "new"
    path.write_bytes(record(message))
    batch = poll(path, previous)
    assert [entry.message for entry in batch.entries] == [message]
    assert batch.position.offset == path.stat().st_size


def test_read_limits_preserve_partial_record(tmp_path, monkeypatch):
    path = tmp_path / "app.jsonl"
    path.touch()
    previous = poll(path).position
    monkeypatch.setattr(reader, "MAX_BATCH_BYTES", len(record()) + 4)
    append(path, record() * 3)
    for _ in range(3):
        batch = poll(path, previous)
        assert len(batch.entries) == 1
        previous = batch.position
    assert previous.offset == path.stat().st_size
    monkeypatch.setattr(reader, "MAX_LINES", 2)
    append(path, b"\n\n" + record())
    limited = poll(path, previous)
    assert limited.position.offset == previous.offset + 2
    assert len(poll(path, limited.position).entries) == 1


def test_oversize_line_is_counted_once_and_skipped_until_newline(tmp_path):
    path = tmp_path / "app.jsonl"
    path.touch()
    initial = poll(path)
    append(path, b"x" * (reader.MAX_BATCH_BYTES + 32))
    skipped = poll(path, initial.position)
    assert skipped.invalid_lines == 1 and skipped.position.discarding
    assert skipped.position.offset == reader.MAX_BATCH_BYTES
    append(path, record("fragment") + record("next"))
    batch = poll(path, skipped.position)
    assert [entry.message for entry in batch.entries] == ["next"]
    assert batch.invalid_lines == 0 and not batch.position.discarding


def test_rejects_file_outside_root(tmp_path):
    root = tmp_path / "logs"
    root.mkdir()
    (tmp_path / "outside").write_bytes(record())
    with pytest.raises(LogSourceError):
        read_batch(root, "../outside", "payments", None)
