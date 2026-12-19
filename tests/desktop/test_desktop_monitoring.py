import json
import time
import tkinter as tk
from functools import partial
from tkinter import ttk
from uuid import UUID, uuid4

import httpx
import pytest

from logwarden.desktop.api import PAGE_SIZE, ApiError, DesktopApi
from logwarden.desktop.app import Desktop
from logwarden.services.schemas import ServiceUpdate

NOW = "2026-01-02T03:04:05Z"
SERVICE, RULE, GROUP, INCIDENT = (str(uuid4()) for _ in range(4))
BASE = f"services/{SERVICE}"
RULES = BASE + "/detection-rules"


@pytest.fixture
def server():
    calls = []
    profile = {
        "id": str(uuid4()), "username": "alex", "role": "admin", "is_active": True,
        "created_at": NOW, "updated_at": NOW, "last_login_at": NOW,
    }
    service = {
        "id": SERVICE, "name": "payments", "description": "Billing", "environment": "staging",
        "log_path": "billing/app.jsonl", "is_monitoring_enabled": True, "auto_investigation": True,
        "auto_openrouter_model": "vendor/model", "created_at": NOW, "updated_at": NOW,
    }
    rule = {
        "id": RULE, "name": "HTTP errors", "service_id": SERVICE, "threshold": 2, "window_seconds": 60,
        "dedup_window_seconds": 300, "status_code": 500, "level": "ERROR", "is_enabled": True,
        "created_at": NOW, "updated_at": NOW,
    }
    group = {
        **rule, "rule_id": RULE, "rule_name": rule["name"], "group_id": GROUP, "incident_id": INCIDENT,
        "first_seen_at": NOW, "last_seen_at": NOW, "occurrence_count": 2,
    }

    def serve(request):
        assert request.url.path.startswith("/prefix/api/v1/")
        path = request.url.path.removeprefix("/prefix/api/v1/")
        method = request.method
        body = json.loads(request.content) if request.content else {}
        calls.append((method, path, body, dict(request.url.params)))
        if path == "auth/login":
            return httpx.Response(200, json={"access_token": "a", "refresh_token": "b", "expires_in": 600})
        assert request.headers["authorization"] == "Bearer a"
        if path == "auth/me":
            return httpx.Response(200, json=profile)
        if path in ("incidents", "investigations"):
            return httpx.Response(200, json=[])
        if path == f"incidents/{INCIDENT}":
            return httpx.Response(200, json={
                "id": INCIDENT, "service_id": SERVICE, "service_name": "payments", "description": "Timeout",
                "error_code": 500, "created_at": NOW, "updated_at": NOW,
            })
        if path == BASE + "/monitoring":
            return httpx.Response(200, json={
                "service_id": SERVICE, "is_monitoring_enabled": service["is_monitoring_enabled"],
                "entries_read": 123, "invalid_lines": 2, "last_checked_at": NOW, "byte_offset": 456,
                "last_error": "Cannot read the log file" if service["environment"] == "staging" else None,
            })
        if path == BASE + "/detection-groups":
            return httpx.Response(200, json=[group])
        if path == BASE + "/detections":
            return httpx.Response(200, json=[{**group, "id": str(uuid4()), "triggered_at": NOW}])
        for route, key, item in (("services", SERVICE, service), (RULES, RULE, rule)):
            if path == route:
                if method == "GET":
                    return httpx.Response(200, json=[item] if item else [])
                assert method == "POST"
                item.update(body)
                return httpx.Response(201, json=item)
            if path == f"{route}/{key}":
                if method == "DELETE":
                    item.clear()
                    return httpx.Response(204)
                if method == "PATCH":
                    if body.get("name") == "duplicate":
                        return httpx.Response(409, json={"detail": "Service already exists in this environment"})
                    item.update(body)
                return httpx.Response(200, json=item)
        pytest.fail(f"Unexpected request {method} {path}")

    api = DesktopApi("https://server.test/prefix", transport=httpx.MockTransport(serve))
    api.login("alex", "test")
    return api, calls, profile


def widgets(parent):
    for child in parent.winfo_children():
        yield child
        yield from widgets(child)


@pytest.fixture
def window(server, desktop_root, monkeypatch):
    ui = Desktop(desktop_root)
    ui.api = server[0]
    ui.show_profile(ui.api.profile)
    errors = []
    desktop_root.report_callback_exception = lambda _, error, tb: errors.append(error)
    monkeypatch.setattr("logwarden.desktop.management.messagebox.askyesno", lambda *args, **kwargs: True)

    def controls(kind=ttk.Button):
        return [w for w in widgets(ui.content) if isinstance(w, kind)]

    def click(label=None):
        if label:
            buttons = {w.cget("text"): w for w in controls()}
            assert label in buttons, list(buttons)
            buttons[label].invoke()
        deadline = time.monotonic() + 4
        while ui.busy and time.monotonic() < deadline:
            desktop_root.update()
            time.sleep(0.01)
        assert not errors, errors
        assert not ui.busy

    try:
        ui.incidents()
        click()
        yield ui, controls, click
    finally:
        ui.close()


def enter(widget, value):
    widget.delete(0, "end")
    widget.insert(0, value)


def entries(controls):
    return [w for w in controls(ttk.Entry) if not isinstance(w, ttk.Combobox)]


def test_service_lifecycle_and_confirmation(window, server, monkeypatch):
    ui, controls, click = window
    _, calls, _ = server
    click("Сервисы")
    enter(entries(controls)[0], "pay")
    environment, monitoring = controls(ttk.Combobox)
    environment.set("staging")
    monitoring.set("Выключен")
    click("Найти")
    assert calls[-1][3] == {
        "search": "pay", "environment": "staging", "is_monitoring_enabled": "false",
        "limit": str(PAGE_SIZE + 1), "offset": "0",
    }
    click("Новый сервис")
    name, path, description, model = entries(controls)
    enter(name, "payments")
    enter(path, "../wrong.jsonl")
    click("Сохранить сервис")
    assert "относительный" in ui.notice.get()
    enter(path, "payments/app.jsonl")
    enter(description, "Payments")
    enter(model, "vendor/model")
    for flag in controls(ttk.Checkbutton):
        flag.invoke()
    with monkeypatch.context() as patch:
        patch.setattr("logwarden.desktop.management.messagebox.askyesno", lambda *a, **kw: False)
        click("Сохранить сервис")
        assert not any(path == "services" and method == "POST" for method, path, *_ in calls)
    click("Сохранить сервис")
    payload, = [body for method, route, body, _ in calls if (method, route) == ("POST", "services")]
    assert payload["is_monitoring_enabled"] and payload["auto_investigation"]
    assert payload["auto_openrouter_model"] == "vendor/model" and payload["environment"] == "production"
    details = controls(tk.Text)[0].get("1.0", "end")
    assert "123" in details and "456" in details and "payments/app.jsonl" in details
    click("Настройки")
    enter(entries(controls)[-1], "")
    controls(ttk.Checkbutton)[0].invoke()
    click("Сохранить сервис")
    updates = [body for method, path, body, _ in calls if method == "PATCH" and path == BASE]
    assert updates == [{"auto_openrouter_model": None, "is_monitoring_enabled": False}]
    click("Удалить сервис")
    assert calls[-2][:2] == ("DELETE", BASE)
    assert calls[-1][3]["search"] == "pay"


def test_rule_lifecycle_and_nullable_filter(window, server):
    ui, controls, click = window
    _, calls, _ = server
    click("Сервисы")
    click("Открыть")
    click("Новое правило")
    name, code, threshold, seconds, dedup = entries(controls)
    enter(name, "Timeout")
    click("Сохранить правило")
    assert "уровень" in ui.notice.get()
    controls(ttk.Combobox)[0].set("CRITICAL")
    enter(code, "xyz")
    click("Сохранить правило")
    assert "HTTP" in ui.notice.get()
    enter(code, "504")
    enter(dedup, "0")
    enter(seconds, "90")
    enter(threshold, "5")
    click("Сохранить правило")
    assert ("POST", RULES, {
        "name": "Timeout", "level": "CRITICAL", "status_code": 504, "threshold": 5,
        "window_seconds": 90, "dedup_window_seconds": 0, "is_enabled": True,
    }, {}) in calls
    click("Открыть")
    click("Изменить правило")
    enter(entries(controls)[1], "")
    controls(ttk.Checkbutton)[0].invoke()
    click("Сохранить правило")
    assert ("PATCH", RULES + "/" + RULE, {"status_code": None, "is_enabled": False}, {}) in calls
    click("Удалить правило")
    assert any(call[:2] == ("DELETE", RULES + "/" + RULE) for call in calls)


def test_engineer_views_groups_and_incident_without_writes(window, server):
    _, controls, click = window
    _, calls, profile = server
    profile["role"] = "engineer"
    click("Сервисы")
    assert "Новый сервис" not in {b.cget("text") for b in controls()}
    click("Открыть")
    assert {"Новое правило", "Настройки", "Удалить сервис"}.isdisjoint(b.cget("text") for b in controls())
    click("Открыть")
    assert {"Изменить правило", "Удалить правило"}.isdisjoint(b.cget("text") for b in controls())
    click("Срабатывания правила")
    assert calls[-1][3]["rule_id"] == RULE
    click("Открыть")
    assert calls[-1][3]["group_id"] == GROUP
    click("Открыть инцидент")
    assert calls[-2][1] == f"incidents/{INCIDENT}"
    assert calls[-1][3]["incident_id"] == INCIDENT
    click("‹  Назад")
    assert calls[-1][3]["group_id"] == GROUP
    assert all(call[0] == "GET" for call in calls[1:])
    profile["role"] = "viewer"
    click("Инциденты")
    assert "Сервисы" not in {b.cget("text") for b in controls()}


def test_paging_and_conflicts(server):
    api, calls, _ = server
    key = UUID(SERVICE)
    for load in (partial(api.rules, key), partial(api.detection_groups, key), partial(api.detections, key, UUID(GROUP))):
        load(PAGE_SIZE)
        assert calls[-1][3]["offset"] == str(PAGE_SIZE)
        assert calls[-1][3]["limit"] == str(PAGE_SIZE + 1)
    with pytest.raises(ApiError, match="уже есть"):
        api.update_service(key, ServiceUpdate(name="duplicate"))


def test_compact_monitoring_controls(window):
    ui, controls, click = window
    ui.content.pack_forget()
    ui.content.place(width=720, height=418)

    def check_button(label):
        ui.root.update_idletasks()
        button = next(item for item in controls() if item.cget("text") == label)
        assert button.winfo_height() >= button.winfo_reqheight()

    click("Сервисы")
    click("Новый сервис")
    check_button("Сохранить сервис")
    click("‹  Назад")
    click("Открыть")
    details = controls(tk.Text)[0].get("1.0", "end")
    assert details.splitlines()[0] == "Ошибка чтения · Cannot read the log file"
    check_button("Открыть")
    click("Новое правило")
    check_button("Сохранить правило")
