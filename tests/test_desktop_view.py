import time
import tkinter as tk
from tkinter import ttk
from uuid import uuid4

import httpx
import pytest

from logwarden.desktop.api import DesktopApi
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


def test_login_role_change_and_logout(monkeypatch):
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"Tk display unavailable: {exc}")
    root.withdraw()
    ui = Desktop(root)
    date = "2026-01-03T08:15:00Z"
    profile = {
        "id": str(uuid4()), "username": "alex", "role": "viewer", "is_active": True,
        "created_at": date, "updated_at": date, "last_login_at": date,
    }
    calls = []

    def serve(request):
        path = request.url.path
        calls.append(path)
        if path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if path == "/api/v1/auth/login":
            return httpx.Response(200, json={"access_token": "a", "refresh_token": "b", "expires_in": 900})
        assert request.headers["authorization"] == "Bearer a"
        if path == "/api/v1/auth/me":
            return httpx.Response(200, json=profile)
        if path == "/api/v1/auth/logout":
            return httpx.Response(204)
        assert path == "/api/v1/incidents"
        return httpx.Response(200, json=[])

    def buttons():
        return {b.cget("text"): b for b in widgets(ui.content) if isinstance(b, ttk.Button)}

    def wait():
        deadline = time.monotonic() + 4
        while ui.busy and time.monotonic() < deadline:
            root.update()
            time.sleep(0.01)
        assert not ui.busy

    api = DesktopApi("https://remote.test", transport=httpx.MockTransport(serve))
    monkeypatch.setattr("logwarden.desktop.app.DesktopApi", lambda _: api)
    try:
        _, username, password = [w for w in widgets(ui.content) if isinstance(w, ttk.Entry)]
        assert password.cget("show")
        username.insert(0, "alex")
        password.insert(0, "sample")
        buttons()["Войти"].invoke()
        assert password.get() == ""
        wait()
        assert "viewer" in ui.server.cget("text")
        assert "Новый инцидент" not in buttons()
        profile["role"] = "engineer"
        buttons()["Обновить"].invoke()
        wait()
        assert "engineer" in ui.server.cget("text")
        assert "Новый инцидент" in buttons()
        ui.server.invoke()
        wait()
        assert calls[-1] == "/api/v1/auth/logout"
        assert ui.api is None
        assert "Войти" in buttons()
    finally:
        ui.close()
