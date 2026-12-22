import asyncio
import time
import tkinter as tk
from threading import Event
from tkinter import ttk
from unittest.mock import AsyncMock

import pytest

from logwarden.deployment.bundle import Release
from logwarden.deployment.diagnostics import DiagnosticIssue
from logwarden.deployment.docker_install import DockerAction, DockerRequest
from logwarden.deployment.services import StartedServices
from logwarden.deployment.state import (
    STEPS, ConfigurationStatus, DeploymentState, DeploymentStatus, DeploymentStep, FailureCode,
)
from logwarden.desktop.app import Desktop
from logwarden.desktop.deployment import InstallationProgress
from logwarden.desktop.deployment_job import DeploymentJob
from logwarden.desktop.deployment_progress import (
    ACTIVITY, ERRORS, ISSUES, STAGES, completed_steps, describe, docker_text,
)
from logwarden.users.enums import AdminBootstrapStatus
from tests.deployment.support import configuring

CONFIGURED = configuring()
PLAN = CONFIGURED.plan


def diagnostics():
    running = DeploymentState(plan=PLAN).start().complete_step(DeploymentStep.CONNECT)
    return running.complete_diagnostics(CONFIGURED.diagnostics)


def test_progress_is_based_on_completed_steps_and_messages_cover_all_cases():
    assert tuple(STAGES) == tuple(ACTIVITY) == STEPS
    assert set(ISSUES) == set(DiagnosticIssue)
    assert set(ERRORS) == set(FailureCode)
    assert completed_steps(DeploymentState(plan=PLAN)) == 0
    assert completed_steps(diagnostics()) == completed_steps(diagnostics().cancel()) == 1
    assert completed_steps(diagnostics().confirm()) == 2
    for failure in FailureCode:
        state = CONFIGURED.fail(failure)
        assert describe(state) == ERRORS[failure]
        assert completed_steps(state) == 3


def test_blockers_and_warnings_include_relevant_ports_without_an_install_prompt():
    report = CONFIGURED.diagnostics.model_copy(update={
        "busy_ports": (PLAN.api_port, PLAN.redis_port), "memory_bytes": 1024**3, "install_writable": False,
    })
    state = DeploymentState(plan=PLAN).start().complete_step(DeploymentStep.CONNECT).complete_diagnostics(report)
    text = describe(state)
    assert state.status == DeploymentStatus.FAILED
    assert "8000" in text and "16379" in text and "Install" not in text
    assert ISSUES[DiagnosticIssue.INSTALL_NOT_WRITABLE] in text and ISSUES[DiagnosticIssue.LOW_MEMORY] in text


def test_docker_consent_lists_changes_before_approval():
    request = DockerRequest(PLAN, DockerAction.INSTALL_ENGINE, ("docker-ce",), True, True)
    text = docker_text(request)
    assert all(value in text for value in ("sudo", "docker-ce", "ca-certificates", "curl", "repository"))


def test_cancel_before_worker_start_skips_connection():
    job = DeploymentJob()
    job.cancel()
    engine = AsyncMock()
    result = job.run(engine, PLAN)
    assert result.status == DeploymentStatus.CANCELLED
    engine.deploy.assert_not_awaited()


class Engine:
    def __init__(self):
        self.stopped = Event()
        self.approved = False
        self.admin = None

    async def deploy(self, plan, *, on_progress, confirm, confirm_docker, request_admin):
        state = diagnostics()
        try:
            on_progress(state)
            self.approved = await confirm(state)
            assert self.approved is True
            state = state.confirm()
            on_progress(state)
            assert await confirm_docker(DockerRequest(plan, DockerAction.USE_SUDO, (), True)) is True
            state = state.complete_docker(CONFIGURED.docker)
            on_progress(state)
            state = state.complete_configuration(ConfigurationStatus.CREATED)
            on_progress(state)
            state = state.complete_upload(Release(version=plan.version, sha256="d" * 64, file_count=220, size_bytes=123))
            on_progress(state)
            state = state.complete_start(StartedServices(
                healthy=("api", "worker", "beat", "redis", "postgres"), migration_exit_code=0,
            ))
            on_progress(state)
            self.admin = await request_admin(state)
            state = state.complete_bootstrap(AdminBootstrapStatus.CREATED)
            on_progress(state)
            state = state.complete_step(DeploymentStep.VERIFY)
            on_progress(state)
            return state
        except asyncio.CancelledError:
            on_progress(state.cancel())
            raise
        finally:
            self.stopped.set()


def widgets(parent, kind):
    for child in parent.winfo_children():
        if isinstance(child, kind):
            yield child
        yield from widgets(child, kind)


def buttons(app):
    return {item.cget("text"): item for item in widgets(app.content, ttk.Button)}


def wait_for(app, condition):
    deadline = time.monotonic() + 6
    while not condition() and time.monotonic() < deadline:
        app.root.update()
        time.sleep(0.01)
    assert condition()


@pytest.fixture
def desktop(desktop_root):
    app = Desktop(desktop_root)
    yield app
    if app.root.winfo_exists():
        app.close()


def test_connection_form_validates_before_connecting(desktop, monkeypatch, tmp_path):
    captured = []
    monkeypatch.setattr(
        "logwarden.desktop.deployment.InstallationProgress",
        lambda *args, private_key, back: captured.append((*args, private_key)),
    )
    buttons(desktop)["Install on server"].invoke()
    submit = buttons(desktop)["Check server"]
    submit.invoke()
    assert not captured and "Check" in desktop.notice.get()
    host, user, port, key, phrase, directory, api = widgets(desktop.content, ttk.Entry)
    path = tmp_path / "identity"
    path.touch()
    host.insert(0, "node")
    user.insert(0, "operator")
    key.delete(0, "end")
    key.insert(0, str(path))
    assert phrase.cget("show")
    phrase.insert(0, "private-value")
    submit.invoke()
    _, plan, engine, key_path = captured[0]
    assert key_path == path
    assert plan.server == PLAN.server and plan.api_port == 8000 and plan.install_dir == "/opt/logwarden"
    assert engine.connector.private_key == path and phrase.get() == ""
    assert "private-value" not in repr(engine.connector) + plan.model_dump_json()


def test_close_while_waiting_for_confirmation_releases_worker(desktop_root):
    app = Desktop(desktop_root)
    engine = Engine()
    view = InstallationProgress(app, PLAN, engine)
    try:
        wait_for(app, lambda: "Install" in buttons(app))
    finally:
        app.close()
    assert view.future.result(timeout=3) is None
    assert engine.stopped.is_set() and not engine.approved


def test_progress_confirmation_docker_and_admin_input(desktop, tmp_path):
    engine = Engine()
    key = tmp_path / "identity"
    view = InstallationProgress(desktop, PLAN, engine, private_key=key)
    wait_for(desktop, lambda: "Install" in buttons(desktop))
    assert not engine.approved and view.bar["value"] == 1
    buttons(desktop)["Install"].invoke()
    wait_for(desktop, lambda: "Allow" in buttons(desktop))
    assert engine.approved and view.bar["value"] == 2
    assert "sudo" in next(widgets(view.panel, tk.Text)).get("1.0", "end")
    buttons(desktop)["Allow"].invoke()
    wait_for(desktop, lambda: "Create administrator" in buttons(desktop))
    assert view.state.status == DeploymentStatus.AWAITING_ADMIN
    username, password, repeat = widgets(view.panel, ttk.Entry)
    assert password.cget("show") and repeat.cget("show")
    username.insert(0, "team_admin")
    password.insert(0, "long private password")
    submit = buttons(desktop)["Create administrator"]
    submit.invoke()
    assert engine.admin is None and "do not match" in desktop.notice.get()
    repeat.insert(0, password.get())
    submit.invoke()
    wait_for(desktop, lambda: not desktop.busy)
    assert engine.admin.username == "team_admin" and view.state.status == DeploymentStatus.SUCCEEDED
    assert view.bar["value"] == len(STEPS)
    assert all(row.cget("text") == "Done" for row in view.rows)
    assert "private" not in next(widgets(view.panel, tk.Text)).get("1.0", "end")
    buttons(desktop)["Save server"].invoke()
    fields = [entry.get() for entry in widgets(desktop.content, ttk.Entry)]
    assert fields == [PLAN.server.host, PLAN.server.host, PLAN.server.username, "22", str(key), PLAN.install_dir, "8000"]


@pytest.mark.parametrize("navigate", [True, False])
def test_cancel_while_waiting_does_not_authorize_changes(desktop, navigate):
    engine = Engine()
    view = InstallationProgress(desktop, PLAN, engine)
    wait_for(desktop, lambda: "Install" in buttons(desktop))
    if navigate:
        desktop.connection()
    else:
        buttons(desktop)["Cancel"].invoke()
    wait_for(desktop, lambda: view.future.done() and not desktop.busy)
    assert engine.stopped.is_set() and not engine.approved
    if navigate:
        assert "Sign in" in buttons(desktop)
    else:
        assert view.state.status == DeploymentStatus.CANCELLED and view.bar["value"] == 1


@pytest.mark.parametrize("unexpected", [True, False])
def test_error_does_not_leak_server_output_or_show_success(desktop, unexpected):
    engine = AsyncMock()
    if unexpected:
        engine.deploy.side_effect = RuntimeError("private output")
    else:
        engine.deploy.return_value = CONFIGURED.fail(FailureCode.CONFIGURATION_CONFLICT)
    view = InstallationProgress(desktop, PLAN, engine)
    wait_for(desktop, lambda: not desktop.busy)
    output = next(widgets(view.panel, tk.Text)).get("1.0", "end")
    assert "private" not in output and view.bar["value"] < len(STEPS)
    assert "Installation settings" in buttons(desktop)
    if not unexpected:
        assert ".env" in output and view.rows[3].cget("text") == "Failed"


def test_edit_settings_leaves_review_without_installing_or_reusing_secrets(desktop, tmp_path):
    engine = Engine()
    path = tmp_path / "key"
    view = InstallationProgress(desktop, PLAN, engine, private_key=path)
    wait_for(desktop, lambda: "Edit settings" in buttons(desktop))
    buttons(desktop)["Edit settings"].invoke()
    wait_for(desktop, lambda: "Check server" in buttons(desktop))
    assert view.future.done() and engine.stopped.is_set() and not engine.approved
    fields = [entry.get() for entry in widgets(desktop.content, ttk.Entry)]
    assert fields == [PLAN.server.host, PLAN.server.username, "22", str(path), "", PLAN.install_dir, "8000"]
