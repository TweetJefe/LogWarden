import json
import time
import tkinter as tk
from datetime import datetime
from tkinter import ttk
from uuid import UUID, uuid4

import httpx
import pytest

from logwarden.audit.enums import AuditAction
from logwarden.audit.schemas import AuditFilters
from logwarden.auth.permissions import Permission
from logwarden.auth.schemas import PasswordChange
from logwarden.desktop.api import PAGE_SIZE, ApiError, DesktopApi, SessionExpired
from logwarden.desktop.app import Desktop
from logwarden.desktop.audit_view import date_bound
from logwarden.users.enums import UserRole
from logwarden.users.schemas import UserCreate, UserUpdate

NOW = "2026-01-02T03:04:05Z"
PASSWORD = "ExamplePassword123!"
NEXT = "NewExamplePassword123!"
OWNER = {
    "id": str(uuid4()), "username": "alex", "role": "admin", "is_active": True,
    "created_at": NOW, "updated_at": NOW, "last_login_at": NOW,
}
MEMBER = {**OWNER, "id": str(uuid4()), "username": "member", "role": "viewer"}
SESSION = {
    "id": str(uuid4()), "created_at": NOW, "refreshed_at": None,
    "expires_at": "2027-01-02T03:04:05Z", "is_current": True,
}
EVENT = {
    "id": str(uuid4()), "actor_id": OWNER["id"], "target_user_id": MEMBER["id"],
    "created_at": NOW, "action": "user.role_changed", "details": {"previous_role": "viewer", "role": "engineer"},
}


@pytest.fixture
def client():
    calls = []
    owner, member = OWNER.copy(), MEMBER.copy()

    def serve(request):
        assert request.url.path.startswith("/prefix/api/v1/")
        path = request.url.path.removeprefix("/prefix/api/v1/")
        body = json.loads(request.content) if request.content else {}
        calls.append((request.method, path, body, dict(request.url.params)))
        if path == "auth/login":
            return httpx.Response(200, json={"access_token": "a", "refresh_token": "b", "expires_in": 600})
        assert request.headers["authorization"] == "Bearer a"
        if path == "auth/me":
            return httpx.Response(200, json=owner)
        if path == "incidents":
            return httpx.Response(200, json=[])
        if path == "users":
            return httpx.Response(200, json=[member]) if request.method == "GET" else httpx.Response(201, json=member)
        if path == "investigations/usage":
            period = request.url.params["period"]
            count = 0 if period == "today" else 1
            totals = {
                "investigations": count, "automatic": count, "failed": 0, "missing_metrics": 0,
                "http_attempts": 2 * count, "priced_attempts": count, "steps_without_tokens": 0,
                "reported_credits": "0.001" if count else None,
                "input_tokens": 1000 if count else None, "output_tokens": 60 if count else None,
            }
            return httpx.Response(200, json={
                "start": "2026-01-01T00:00:00Z", "end": NOW, "period": period, "totals": totals,
                "by_model": [{**totals, "model_name": "vendor/main"}] if count else [],
                "by_agent": [{**totals, "stage": "log"}] if count else [],
            })
        if path == "audit-logs":
            return httpx.Response(200, json=[EVENT])
        if path.endswith("/password"):
            if body["current_password"] != PASSWORD:
                return httpx.Response(401, json={"detail": "Invalid username or password"})
            return httpx.Response(204)
        if "/sessions" in path:
            if request.method == "DELETE":
                return httpx.Response(204)
            return httpx.Response(200, json=[{**SESSION, "is_current": path.startswith("auth/me")}])
        if path.startswith("users/"):
            row = owner if owner["id"] in path else member
            row.update(body)
            return httpx.Response(200, json=row)
        pytest.fail(f"Unexpected request {path}")

    api = DesktopApi("https://server.test/prefix", transport=httpx.MockTransport(serve))
    api.login("alex", PASSWORD)
    return api, calls, owner


def test_team_api_contract(client):
    api, calls, _ = client
    assert api.users(25, "ME", UserRole.VIEWER, False)[0].username == "member"
    assert calls[-1][3] == {
        "offset": "25", "limit": str(PAGE_SIZE + 1), "search": "ME", "role": "viewer", "is_active": "false",
    }
    member = api.create_user(UserCreate(username="member", password=PASSWORD))
    assert calls[-1][:3] == ("POST", "users", {"username": "member", "password": PASSWORD})
    assert api.user(member.id) == member
    assert api.rename_user(member.id, UserUpdate(username="changed")).username == "changed"
    assert calls[-1][:3] == ("PATCH", f"users/{member.id}", {"username": "changed"})
    assert api.change_role(member.id, UserRole.ENGINEER).role == UserRole.ENGINEER
    assert calls[-1][:3] == ("PATCH", f"users/{member.id}/role", {"role": "engineer"})
    assert not api.change_status(member.id, False).is_active
    assert calls[-1][:3] == ("PATCH", f"users/{member.id}/status", {"is_active": False})
    assert api.profile.is_active
    api.change_role(api.profile.id, UserRole.VIEWER)
    assert not api.allows(Permission.USER_READ)
    api.change_status(api.profile.id, False)
    assert api.profile is None


def test_incorrect_password_does_not_refresh_or_discard_session(client):
    api, calls, _ = client
    data = PasswordChange(current_password="wrong", new_password=NEXT)
    member = UUID(MEMBER["id"])
    for target in (None, member):
        with pytest.raises(ApiError, match="Неверный текущий пароль"):
            api.change_password(data, target)
    assert not any(path == "auth/refresh" for _, path, *_ in calls)
    assert api.profile is not None
    data = PasswordChange(current_password=PASSWORD, new_password=NEXT)
    api.change_password(data, member)
    assert calls[-1][:3] == (
        "PATCH", f"users/{member}/password", {"current_password": PASSWORD, "new_password": NEXT},
    )
    assert api.profile is not None
    api.change_password(data)
    assert calls[-1][1] == "auth/me/password"
    assert api.profile is None
    with pytest.raises(SessionExpired):
        api.refresh_profile()


@pytest.mark.parametrize("all_sessions", [True, False])
def test_session_ownership_and_local_logout(client, all_sessions):
    api, calls, _ = client
    for target in (UUID(MEMBER["id"]), None):
        session = api.sessions(0, target)[0]
        path = f"users/{target}/sessions" if target else "auth/me/sessions"
        assert calls[-1][1] == path
        if all_sessions:
            api.revoke_all_sessions(target)
        else:
            api.revoke_session(session, target)
            path += f"/{session.id}"
        assert calls[-1][:2] == ("DELETE", path)
        assert (api.profile is None) == (target is None)


def test_audit_filters_and_inclusive_local_day(client):
    api, calls, _ = client
    start = date_bound("31.12.2026")
    end = date_bound("31.12.2026", end=True)
    assert end == datetime(2027, 1, 1).astimezone()
    filters = AuditFilters(
        actor_id=OWNER["id"], target_user_id=MEMBER["id"], action=AuditAction.ROLE_CHANGED,
        created_from=start, created_to=end, offset=25, limit=26,
    )
    assert api.audit_events(filters)[0].details.role == UserRole.ENGINEER
    assert calls[-1][3] == {key: str(value) for key, value in filters.model_dump(mode="json").items()}


def descendants(parent):
    for child in parent.winfo_children():
        yield child
        yield from descendants(child)


@pytest.fixture
def window(client, monkeypatch, desktop_root):
    root = desktop_root
    errors = []
    root.report_callback_exception = lambda _, error, tb: errors.append(error)
    ui = Desktop(root)
    ui.api = client[0]
    ui.show_profile(ui.api.profile)
    monkeypatch.setattr("logwarden.desktop.management.messagebox.askyesno", lambda *a, **kw: True)

    def controls(kind=ttk.Button):
        return [w for w in descendants(ui.content) if isinstance(w, kind)]

    def click(name=None):
        if name:
            buttons = {w.cget("text"): w for w in controls()}
            assert name in buttons, list(buttons)
            buttons[name].invoke()
        deadline = time.monotonic() + 5
        while ui.busy and time.monotonic() < deadline:
            root.update()
            time.sleep(0.01)
        assert not errors, errors
        assert not ui.busy

    try:
        ui.incidents()
        click()
        yield ui, controls, click
    finally:
        ui.close()


def test_admin_opens_budget_notification_and_usage(window, client):
    ui, controls, click = window
    api, calls, _ = client
    previous = api.transport
    event = {
        "id": str(uuid4()), "kind": "budget.blocked", "incident_id": None, "investigation_id": None,
        "service_name": None, "error_code": None, "created_at": NOW, "read_at": None,
        "budget": {"period": "day", "starts_on": "2026-01-02", "limit": "1", "used": "0.91", "requested": "0.15"},
    }

    def serve(request):
        path = request.url.path.removeprefix("/prefix/api/v1/")
        if path == "notifications/unread-count":
            return httpx.Response(200, json={"count": int(event["read_at"] is None)})
        if path == "notifications":
            return httpx.Response(200, json=[event])
        if path == "notifications/read":
            assert json.loads(request.content)["ids"] == [event["id"]]
            event["read_at"] = NOW
            return httpx.Response(204)
        return previous.handle_request(request)

    api.transport = httpx.MockTransport(serve)
    ui.notifications.show()
    click()
    assert controls(ttk.Treeview)[0].item("0", "values")[1:3] == ("Недостаточно бюджета", "Суточный")
    click("Открыть")
    assert event["read_at"] == NOW
    text = controls(tk.Text)[0].get("1.0", "end")
    assert "0.91 из 1" in text and "0.15" in text and "02.01.2026 UTC" in text
    click("Расходы AI за сегодня")
    assert any(path == "investigations/usage" and params == {"period": "today"} for _, path, _, params in calls)


def test_admin_usage_periods_and_breakdowns(window, client):
    ui, controls, click = window
    _, calls, _ = client
    click("Расходы AI")
    assert calls[-1][1:] == ("investigations/usage", {}, {"period": "month"})
    models, agents = controls(ttk.Treeview)
    assert models.item("0", "values") == ("vendor/main", "1", "2", "1 000", "60", "0,001")
    assert agents.item("0", "values")[0] == "Логи"
    assert any("1 из 2" in label.cget("text") for label in controls(ttk.Label))
    click("Сегодня")
    assert calls[-1][3] == {"period": "today"}
    assert not controls(ttk.Treeview)
    assert any("расследований с OpenRouter нет" in label.cget("text") for label in controls(ttk.Label))
    click("7 дней")
    click("Обновить")
    assert calls[-1][3] == {"period": "7d"}
    assert len(controls(ttk.Treeview)) == 2


def test_team_actions_and_filtered_history(window, client):
    ui, controls, click = window
    _, calls, _ = client
    click("Команда")
    click("Добавить участника")
    name, password, repeat = controls(ttk.Entry)
    assert password.cget("show") and repeat.cget("show")
    name.insert(0, "member")
    password.insert(0, PASSWORD)
    click("Создать участника")
    assert "не совпадают" in ui.notice.get()
    repeat.insert(0, PASSWORD)
    click("Создать участника")
    controls(ttk.Combobox)[0].set("Инженер")
    click("Изменить роль")
    assert calls[-1][2] == {"role": "engineer"}
    click("Заблокировать")
    click("Разблокировать")
    click("История")
    assert calls[-1][3]["target_user_id"] == MEMBER["id"]
    click("Открыть")
    assert "Наблюдатель → Инженер" in controls(tk.Text)[0].get("1.0", "end")
    click("‹  Назад")
    click("‹  Назад")
    click("Сбросить пароль")
    for field, value in zip(controls(ttk.Entry), (PASSWORD, NEXT, NEXT), strict=True):
        assert field.cget("show")
        field.insert(0, value)
    click("Сбросить пароль")
    assert calls[-1][1] == f"users/{MEMBER['id']}/password"
    assert ui.api.profile is not None


def test_viewer_navigation_and_current_session(window, client):
    ui, controls, click = window
    _, _, owner = client
    owner["role"] = "viewer"
    click("Команда")
    links = {button.cget("text") for button in controls()}
    assert {"Команда", "Журнал действий", "Расходы AI"}.isdisjoint(links)
    click("Мой профиль")
    click("Мои сессии")
    tree = controls(ttk.Treeview)[0]
    assert tree.item("0", "values")[0] == "Текущая"
    click("Завершить выбранную")
    assert ui.api is None
    assert "Войти" in {button.cget("text") for button in controls()}


@pytest.mark.parametrize("role, fallback", [("viewer", False), ("engineer", False), ("engineer", True)])
def test_notification_center_respects_role_and_read_state(window, client, role, fallback):
    ui, controls, click = window
    api, _, owner = client
    owner["role"] = role
    incident_id, run_id = str(uuid4()), str(uuid4())
    events = [
        {"id": str(uuid4()), "kind": kind, "incident_id": incident_id, "investigation_id": target,
         "service_name": "payments", "error_code": 500, "created_at": NOW, "read_at": None}
        for kind, target in [("investigation.completed", run_id), ("incident.created", None)]
    ]
    if fallback:
        events[0]["local_fallback"] = True
    paths = []

    def serve(request):
        path = request.url.path.removeprefix("/prefix/api/v1/")
        paths.append(path)
        assert request.headers["authorization"] == "Bearer a"
        unread = [row for row in events if row["read_at"] is None]
        if path == "auth/me":
            return httpx.Response(200, json=owner)
        if path == "notifications/unread-count":
            return httpx.Response(200, json={"count": len(unread)})
        if path == "notifications":
            assert request.url.params["limit"] == str(PAGE_SIZE + 1)
            return httpx.Response(200, json=unread if request.url.params["unread_only"] == "true" else events)
        if path == "notifications/read":
            assert request.method == "PUT"
            for row in events:
                if row["id"] in json.loads(request.content)["ids"]:
                    row["read_at"] = NOW
            return httpx.Response(204)
        if path == f"incidents/{incident_id}":
            return httpx.Response(200, json={
                "id": incident_id, "service_name": "payments", "error_code": 500,
                "description": "Timeout", "created_at": NOW, "updated_at": NOW,
            })
        if path == "investigations":
            return httpx.Response(200, json=[])
        if path == f"investigations/{run_id}":
            return httpx.Response(200, json={
                "id": run_id, "incident_id": incident_id, "status": "completed", "created_at": NOW,
                "queued_at": NOW, "started_at": NOW, "finished_at": NOW,
                "model_provider": "openrouter" if fallback else "local",
                "model_name": "openrouter/free" if fallback else "log-errors", "error_message": None,
                "result": {"analyzed_lines": 1, "errors": [], "fallback_reason": "openrouter_rate_limit" if fallback else None},
            })
        pytest.fail(f"Unexpected request {path}")

    def wait_count(label):
        deadline = time.monotonic() + 3
        while ui.notifications.button.cget("text") != label and time.monotonic() < deadline:
            ui.root.update()
            time.sleep(0.01)
        assert ui.notifications.button.cget("text") == label

    api.transport = httpx.MockTransport(serve)
    ui.notifications.start()
    wait_count("Уведомления · 2")
    ui.notifications.button.invoke()
    click()
    click("Только непрочитанные")
    assert len(controls(ttk.Treeview)[0].get_children()) == 2
    if fallback:
        assert controls(ttk.Treeview)[0].item("0", "values")[1] == "Локальный отчёт готов"
    click("Открыть")
    if fallback:
        assert any("Локальный отчёт вместо OpenRouter" in w.cget("text") for w in controls(ttk.Label))
    assert (f"investigations/{run_id}" in paths) == (role == "engineer")
    assert (f"incidents/{incident_id}" in paths) == (role == "viewer")
    wait_count("Уведомления · 1")
    click("‹  Назад")
    assert len(controls(ttk.Treeview)[0].get_children()) == 1
    click("Прочитать страницу")
    wait_count("Уведомления")
    assert not controls(ttk.Treeview)
    click("Показать все")
    assert len(controls(ttk.Treeview)[0].get_children()) == 2
    ui.connection()
    assert ui.notifications.timer is None and not ui.notifications.button.winfo_manager()
