import time
import tkinter as tk
from uuid import uuid4

import pytest

from logwarden.desktop.app import Desktop
from logwarden.evidence.schemas import EvidenceResponse
from logwarden.investigations.schemas import InvestigationDetail


def widgets(parent):
    for child in parent.winfo_children():
        yield child
        yield from widgets(child)


def test_report_reference_opens_matching_snapshot_line(monkeypatch):
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"Tk display unavailable: {exc}")
    root.withdraw()
    ui = Desktop(root)
    run_id = uuid4()
    date = "2026-01-03T08:15:00Z"
    run = InvestigationDetail(
        id=run_id, incident_id=uuid4(), status="completed", created_at=date, queued_at=date,
        started_at=date, finished_at=date, model_provider="openrouter", model_name="vendor/model",
        error_message=None, result={
            "analyzed_lines": 2, "errors": [], "report": {
                "summary": "Запрос завершился по таймауту.", "assessment": "hypotheses",
                "hypotheses": [{"explanation": "Возможна задержка БД", "confidence": "low", "line_numbers": [17]}],
                "next_steps": ["Проверить время ответа БД"], "analyzed_line_numbers": [2, 17],
            },
        },
    )
    evidence = EvidenceResponse(
        investigation_id=run_id, service_name="payments", source_path="app.jsonl", window_start=date,
        window_end=date, created_at=date, matched_count=2, lines=[
            {"line_number": 2, "raw_line": "first"}, {"line_number": 17, "raw_line": "original timeout"},
        ],
    )

    class Api:
        def evidence(self, selected):
            assert selected == run_id
            return evidence

    ui.api = Api()
    callbacks = {}
    original_bind = tk.Text.tag_bind

    def capture_binding(widget, tag, sequence, callback):
        callbacks[tag] = callback
        return original_bind(widget, tag, sequence, callback)

    monkeypatch.setattr(tk.Text, "tag_bind", capture_binding)
    try:
        ui.run(run_id, ui.connection, run)
        report = next(w for w in widgets(ui.content) if isinstance(w, tk.Text))
        assert "Возможна задержка БД" in report.get("1.0", "end")
        assert "Проверить время ответа БД" in report.get("1.0", "end")
        callbacks["line-17"](None)
        deadline = time.monotonic() + 3
        while ui.busy and time.monotonic() < deadline:
            root.update()
            time.sleep(0.01)
        text = next(w for w in widgets(ui.content) if isinstance(w, tk.Text))
        start, end = text.tag_ranges("highlight")
        assert text.get(start, end).strip() == "17    original timeout"
    finally:
        ui.close()
