import time
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
from uuid import uuid4

import httpx

from logwarden.desktop.api import DesktopApi
from logwarden.desktop.app import Desktop
from logwarden.evidence.schemas import EvidenceResponse
from logwarden.investigations.schemas import InvestigationDetail


def widgets(parent):
    for child in parent.winfo_children():
        yield child
        yield from widgets(child)


def test_new_run_switches_models_and_keeps_plain_local_mode(monkeypatch, desktop_root):
    ui = Desktop(desktop_root)
    incident = SimpleNamespace(service_name="payments", id=uuid4())
    created = []
    ui.api = SimpleNamespace(create_run=created.append)
    monkeypatch.setattr(ui, "request", lambda action, callback: action())
    try:
        ui.new_run(incident, ui.connection)
        modes = {w.cget("value"): w for w in widgets(ui.content) if isinstance(w, ttk.Radiobutton)}
        field, = [w for w in widgets(ui.content) if isinstance(w, ttk.Entry)]
        submit = next(w for w in widgets(ui.content) if isinstance(w, ttk.Button) and w.cget("text") == "Create investigation")
        assert field.instate(["disabled"])
        submit.invoke()
        modes["ollama"].invoke()
        submit.invoke()
        assert len(created) == 1 and "Ollama" in ui.notice.get()
        field.insert(0, " qwen2.5:7b ")
        submit.invoke()
        modes["openrouter"].invoke()
        assert field.get() == ""
        field.insert(0, "vendor/model")
        submit.invoke()
        modes["openai-compatible"].invoke()
        assert field.get() == ""
        submit.invoke()
        assert len(created) == 3 and "OpenAI" in ui.notice.get()
        field.insert(0, " team/Model-7B ")
        modes["openai-compatible"].invoke()
        submit.invoke()
        assert [(run.model_provider, run.model_name) for run in created] == [
            ("local", "log-errors"), ("ollama", "qwen2.5:7b"), ("openrouter", "vendor/model"),
            ("openai-compatible", "team/Model-7B"),
        ]
    finally:
        ui.close()


def test_report_reference_opens_matching_snapshot_line(monkeypatch, desktop_root):
    root = desktop_root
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
        content = report.get("1.0", "end")
        assert "AI report" in content and "Confidence: low" in content
        assert "Next steps" in content and "Line 17" in content
        assert "Возможна задержка БД" in content
        assert "Проверить время ответа БД" in content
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


def test_login_role_change_and_logout(monkeypatch, desktop_root):
    root = desktop_root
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
        if path == "/api/v1/notifications/unread-count":
            return httpx.Response(200, json={"count": 0})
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
        buttons()["Sign in"].invoke()
        assert password.get() == ""
        wait()
        assert "viewer" in ui.server.cget("text")
        assert "New incident" not in buttons()
        profile["role"] = "engineer"
        buttons()["Refresh"].invoke()
        wait()
        assert "engineer" in ui.server.cget("text")
        assert "New incident" in buttons()
        ui.server.invoke()
        wait()
        assert calls[-1] == "/api/v1/auth/logout"
        assert ui.api is None
        assert "Sign in" in buttons()
    finally:
        ui.close()


def test_code_section_shows_deployed_path_and_line_without_log_link(desktop_root):
    ui = Desktop(desktop_root)
    run_id = uuid4()
    date = "2026-01-03T08:15:00Z"
    sha = "a" * 40
    run = InvestigationDetail(
        id=run_id, incident_id=uuid4(), status="completed", created_at=date, queued_at=date,
        started_at=date, finished_at=date, model_provider="openrouter", model_name="vendor/model",
        error_message=None, result={
            "analyzed_lines": 1, "errors": [],
            "code_context": {
                "commit_sha": sha, "deployed_at": date, "status": "available",
                "locations": [dict(path="src/db.py", start_line=10, end_line=16, line_number=12, log_line_numbers=[1])],
            },
            "final_report": {
                "context": dict(investigation_id=run_id, service_name="demo", window_start=date, window_end=date),
                "assessment": "hypotheses", "next_steps": [],
                "sections": [
                    dict(source="log", status="completed", summary="Timeout", findings=[]),
                    dict(source="code", status="completed", summary="Check pool limit", findings=[
                        dict(explanation="Pool contention", confidence="low", evidence_ids=[f"code:{sha}:1:12"]),
                    ]),
                ],
            },
        },
    )
    try:
        text = tk.Text(desktop_root)
        ui.render_result(text, run, lambda line: None)
        content = text.get("1.0", "end")
        assert "Code analysis" in content and "src/db.py:12  aaaaaaaaaa" in content
        assert "line-12" not in text.tag_names()
    finally:
        ui.close()


def test_verified_code_has_distinct_frame_and_log_links(desktop_root):
    ui = Desktop(desktop_root)
    run_id = uuid4()
    date = "2026-01-03T08:15:00Z"
    sha = "b" * 40
    section = dict(source="code", status="completed", summary="Pool wait", findings=[
        dict(explanation="Pool contention", confidence="low", evidence_ids=[f"code:{sha}:1:11"]),
    ])
    run = InvestigationDetail(
        id=run_id, incident_id=uuid4(), status="completed", created_at=date, queued_at=date,
        started_at=date, finished_at=date, model_provider="openrouter", model_name="vendor/model",
        error_message=None, result={
            "analyzed_lines": 1, "errors": [],
            "git_revision": dict(status="verified", commit_sha=sha, deployed_at=date),
            "stack_traces": [dict(log_line_number=87, language="python", frames=[
                dict(file_path="db.py", line_number=12),
            ])],
            "code_context": dict(commit_sha=sha, deployed_at=date, status="available", locations=[
                dict(path="src/db.py", start_line=10, end_line=15, line_number=12, log_line_numbers=[87]),
            ]),
            "verified_code_evidence": [dict(commit_sha=sha, snippet_id=1, path="src/db.py", line_number=11)],
            "code_analysis": dict(investigation_id=run_id, agent="code", status="completed",
                                  summary=section["summary"], findings=section["findings"]),
            "final_report": {
                "context": dict(investigation_id=run_id, service_name="demo", window_start=date, window_end=date),
                "assessment": "hypotheses", "next_steps": [],
                "sections": [dict(source="log", status="completed", summary="Timeout", findings=[]), section],
            },
        },
    )
    try:
        text = tk.Text(desktop_root)
        ui.render_result(text, run, lambda line: None)
        content = text.get("1.0", "end")
        assert "src/db.py:11" in content and sha in content and "Stack frame at line 12" in content
        assert text.tag_ranges("line-87") and not text.tag_ranges("line-11") and not text.tag_ranges("line-12")
        run.result.verified_code_evidence = ()
        text = tk.Text(desktop_root)
        ui.render_result(text, run, lambda line: None)
        assert "Source reference unavailable" in text.get("1.0", "end")
        assert not text.tag_ranges("line-87")
    finally:
        ui.close()
