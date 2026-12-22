import json
from pathlib import Path

import pytest

from logwarden.logs.exceptions import LogParseError, LogSourceError
from logwarden.logs.sources import FileLogSource


def log_line(level: str, message: str) -> str:
    return json.dumps(
        {
            "timestamp": "2026-01-02T03:04:05Z",
            "level": level,
            "service_name": "payments",
            "message": message,
        },
        ensure_ascii=False,
    )


def test_reads_nested_file_with_original_line_numbers(tmp_path):
    directory = tmp_path / "payments"
    directory.mkdir()
    path = directory / "app.jsonl"
    message = "  ошибка\nтаймаут  "
    text = "\r\n\r\n".join([log_line("INFO", "ready"), log_line("ERROR", message)])
    content = text.encode("utf-8-sig")
    path.write_bytes(content)

    entries = list(FileLogSource(tmp_path, max_bytes=len(content)).read("payments/app.jsonl"))

    assert [(item.line_number, item.entry.message) for item in entries] == [(1, "ready"), (3, message)]
    assert path.read_bytes() == content


def test_propagates_parse_error_after_first_entry(tmp_path):
    (tmp_path / "app.jsonl").write_text(log_line("INFO", "ready") + "\n{", encoding="utf-8")
    entries = FileLogSource(tmp_path).read("app.jsonl")

    assert next(entries).line_number == 1
    with pytest.raises(LogParseError) as error:
        next(entries)
    assert error.value.line_number == 2


def test_rejects_missing_root(tmp_path):
    root = tmp_path / "missing"
    with pytest.raises(LogSourceError):
        FileLogSource(root)
    assert not root.exists()


@pytest.mark.parametrize("name", ["missing.jsonl", "."])
def test_requires_existing_regular_file(tmp_path, name):
    with pytest.raises(LogSourceError):
        list(FileLogSource(tmp_path).read(name))


def test_rejects_absolute_path_even_inside_root(tmp_path):
    path = tmp_path / "app.jsonl"
    path.touch()
    with pytest.raises(LogSourceError):
        list(FileLogSource(tmp_path).read(path))


def test_rejects_escape_to_existing_file(tmp_path):
    root = tmp_path / "logs"
    root.mkdir()
    (tmp_path / "outside.jsonl").touch()
    with pytest.raises(LogSourceError):
        list(FileLogSource(root).read(Path("..") / "outside.jsonl"))


def test_rejects_invalid_utf8(tmp_path):
    (tmp_path / "app.jsonl").write_bytes(b"\xff")
    with pytest.raises(LogSourceError, match="UTF-8"):
        list(FileLogSource(tmp_path).read("app.jsonl"))


def test_rejects_file_one_byte_over_limit(tmp_path):
    (tmp_path / "app.jsonl").write_bytes(b" " * 9)
    with pytest.raises(LogSourceError, match="size limit"):
        list(FileLogSource(tmp_path, max_bytes=8).read("app.jsonl"))
