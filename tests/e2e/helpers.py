import json
import time
from contextlib import contextmanager

import pytest


def wait_for(description, check, timeout=25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.15)
    pytest.fail(f"Timed out waiting for {description}")


def wait_for_run(client, run_id):
    def finished():
        detail = client.detail(run_id)
        return detail if detail.status in {"completed", "failed"} else None

    return wait_for("a terminal investigation status", finished)


def rotate_log(path, client, service):
    replacement = path.with_suffix(".new")
    replacement.touch()

    def rotate():
        try:
            replacement.replace(path)
        except PermissionError:
            return False
        return True

    wait_for("the log file to be released", rotate)
    wait_for("log rotation", lambda: client.monitoring_status(service.id).byte_offset == 0)


def deploy(desktop, service, sha, at):
    return desktop.request("POST", f"services/{service.id}/deployments", dict, json={
        "commit_sha": sha, "deployed_at": at.isoformat(),
    })


def provider_calls(stack, *, exclude=()):
    return [
        json.loads(path.read_text(encoding="utf-8"))
        for path in stack.workspace.glob("request-*.json") if path not in exclude
    ]


def requests_for(stack, model):
    return [call for call in provider_calls(stack) if call["body"].get("model") == model]


@contextmanager
def desktop_session(stack, desktop_root):
    from tkinter import ttk

    from logwarden.desktop.app import Desktop

    ui = Desktop(desktop_root)
    errors = []
    desktop_root.report_callback_exception = lambda _, exc, tb: errors.append(exc)

    def controls(kind, parent=ui.content):
        for child in parent.winfo_children():
            if isinstance(child, kind):
                yield child
            yield from controls(kind, child)

    def click(button):
        if isinstance(button, str):
            button = next(item for item in controls(ttk.Button) if item.cget("text") == button)
        button.invoke()

        def idle():
            desktop_root.update()
            assert not errors, errors
            return not ui.busy

        wait_for("desktop request", idle, timeout=12)

    try:
        ui.address.set(stack.url)
        _, username, password = controls(ttk.Entry)
        username.insert(0, stack.credentials["username"])
        password.insert(0, stack.credentials["password"])
        click("Sign in")
        assert ui.api is not None, ui.notice.get()
        yield ui, controls, click
    finally:
        ui.close()
