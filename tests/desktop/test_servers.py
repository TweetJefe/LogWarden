import sqlite3
import time
from concurrent.futures import Future
from contextlib import closing
from threading import Event
from tkinter import ttk
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.schemas import ServerTarget
from logwarden.deployment.state import FailureCode
from logwarden.desktop.app import Desktop
from logwarden.desktop.server_profiles import ProfileError, ServerProfile, ServerProfiles
from logwarden.users.enums import UserRole


@pytest.fixture
def profile(tmp_path):
    key = tmp_path / "key"
    key.write_text("test key contents")
    return ServerProfile(
        name="Payments", server=ServerTarget(host="Node.Test", username="admin", port=2222),
        private_key=key, api_port=9000, install_dir="/srv/logwarden",
    )


@pytest.fixture
def store(tmp_path):
    return ServerProfiles(tmp_path / "local" / "servers.sqlite3")


def test_profiles_survive_reopen_and_never_copy_key_contents(store, profile):
    store.save(profile)
    reopened = ServerProfiles(store.path)
    stored, = reopened.entries()
    assert stored == profile and stored.server.host == "node.test"
    assert b"test key contents" not in store.path.read_bytes()
    with pytest.raises(ProfileError):
        reopened.save(ServerProfile(name=" PAYMENTS ", server=profile.server, private_key=profile.private_key))
    edited = stored.model_copy(update={"name": "Billing", "api_port": 9001})
    reopened.save(edited, previous=stored)
    assert store.entries() == [edited]
    with pytest.raises(ProfileError):
        store.save(profile, previous=stored)
    with pytest.raises(ProfileError):
        store.remove(stored)
    store.remove(edited)
    assert not store.entries() and profile.private_key.read_text() == "test key contents"


@pytest.mark.parametrize("changes", [
    {"name": "  "}, {"private_key": "id_relative"}, {"api_port": 2222}, {"api_port": 0},
    {"install_dir": "/opt/../etc"}, {"password": "secret"}, {"passphrase": "secret"}, {"access_token": "private"},
])
def test_invalid_or_secret_profile_data_is_rejected(profile, changes):
    with pytest.raises(ValidationError):
        ServerProfile.model_validate({**profile.model_dump(), **changes})


def test_corrupt_profile_does_not_expose_raw_data_or_get_overwritten(store, profile):
    store.save(profile)
    with closing(sqlite3.connect(store.path, autocommit=True)) as db:
        db.execute("UPDATE servers SET profile = 'private contents'")
    with pytest.raises(ProfileError) as error:
        store.entries()
    assert "private" not in str(error.value)
    assert b"private contents" in store.path.read_bytes()


def widgets(parent, kind):
    for child in parent.winfo_children():
        if isinstance(child, kind):
            yield child
        yield from widgets(child, kind)


def click(app, caption):
    next(button for button in widgets(app.content, ttk.Button) if button.cget("text") == caption).invoke()


def wait_for(app, condition):
    deadline = time.monotonic() + 6
    while not condition() and time.monotonic() < deadline:
        app.root.update()
        time.sleep(0.01)
    assert condition()


@pytest.fixture
def desktop(desktop_root, store):
    app = Desktop(desktop_root)
    app.servers.store = store
    yield app
    app.close()


def test_update_from_selected_profile_uses_existing_installation(desktop, store, profile, monkeypatch):
    from logwarden.desktop.deployment import local_version

    store.save(profile)
    launch = Mock()
    monkeypatch.setattr("logwarden.desktop.deployment.InstallationProgress", launch)
    click(desktop, "My servers")
    click(desktop, "Update")
    phrase, = widgets(desktop.content, ttk.Entry)
    assert phrase.cget("show")
    phrase.insert(0, "temporary phrase")
    click(desktop, "Check for updates")
    _, plan, engine = launch.call_args.args
    assert plan.server == profile.server and plan.install_dir == profile.install_dir
    assert plan.api_port == profile.api_port and plan.update_existing and plan.version == local_version()
    assert engine.connector.private_key == profile.private_key and not phrase.get()
    assert launch.call_args.kwargs["profile"] == profile
    assert b"temporary phrase" not in store.path.read_bytes()


def test_server_management_view(desktop, profile, store):
    click(desktop, "My servers")
    click(desktop, "Add server")
    click(desktop, "Save")
    assert not store.entries() and desktop.notice.get()
    values = ["Payments", "node.test", "admin", "2222", str(profile.private_key), "/srv/logwarden", "9000"]
    for entry, value in zip(widgets(desktop.content, ttk.Entry), values, strict=True):
        entry.delete(0, "end")
        entry.insert(0, value)
    click(desktop, "Save")
    saved, = store.entries()
    assert saved == profile.model_copy(update={"id": saved.id})
    click(desktop, "Edit")
    name = next(widgets(desktop.content, ttk.Entry))
    name.insert("end", " prod")
    click(desktop, "Save")
    assert store.entries()[0].name == "Payments prod"
    click(desktop, "Delete")
    assert store.entries()
    click(desktop, "Remove profile")
    assert not store.entries() and profile.private_key.exists()


class Connection:
    def __init__(self, profile, *, drop=False):
        self.profile = profile
        self.ready = Future()
        self.closed = Event()
        self.lost = Event()
        self.drop = drop
        self.api = Mock()
        self.api.profile = SimpleNamespace(username="alex", role=UserRole.VIEWER)
        self.api.unread_count.return_value = 0
        self.api.incidents.return_value = []
        self.api.allows.return_value = False

    def close(self):
        self.closed.set()
        self.lost.set()

    def run(self):
        self.ready.set_result(self.api)
        if not self.lost.wait(10):
            raise TimeoutError
        if self.drop:
            raise SSHError(FailureCode.CONNECTION)


@pytest.mark.parametrize("drop", [True, False])
def test_saved_connection_is_kept_until_logout_or_disconnect(desktop, store, profile, monkeypatch, drop):
    store.save(profile)
    session = Connection(profile, drop=drop)
    build = Mock(return_value=session)
    monkeypatch.setattr("logwarden.desktop.servers.ServerConnection", build)
    direct = desktop.address.get()
    click(desktop, "My servers")
    click(desktop, "Connect")
    phrase, username, password = widgets(desktop.content, ttk.Entry)
    assert phrase.cget("show") and password.cget("show")
    phrase.insert(0, "private phrase")
    username.insert(0, "alex")
    password.insert(0, "private password")
    click(desktop, "Sign in")
    wait_for(desktop, lambda: desktop.api is session.api and not desktop.busy)
    saved, connector, login = build.call_args.args
    assert saved == profile and connector.private_key == profile.private_key
    assert connector.passphrase.get_secret_value() == "private phrase"
    assert login.password.get_secret_value() == "private password"
    stored = store.path.read_bytes()
    assert b"private phrase" not in stored and b"private password" not in stored
    assert profile.name in desktop.root.title() and not session.closed.is_set()
    if drop:
        session.lost.set()
    else:
        desktop.server.invoke()
    wait_for(desktop, lambda: desktop.api is None and session.closed.is_set())
    assert desktop.address.get() == direct and desktop.root.title() == "LogWarden"
    if drop:
        assert "lost" in desktop.notice.get()
        session.api.logout.assert_not_called()
    else:
        session.api.logout.assert_called_once_with()


def test_profile_check_does_not_use_account_credentials(desktop, store, profile, monkeypatch):
    store.save(profile)
    session = Connection(profile)
    session.run = Mock(return_value=None)
    build = Mock(return_value=session)
    monkeypatch.setattr("logwarden.desktop.servers.ServerConnection", build)
    desktop.servers.login(profile)
    click(desktop, "Test connection")
    wait_for(desktop, lambda: not desktop.busy)
    assert build.call_args.args[-1] is None
    assert session.closed.is_set() and desktop.api is None
    assert "Connection verified" in desktop.notice.get()


def test_manage_server_backups(desktop, profile, store, monkeypatch, tmp_path):
    from logwarden.deployment.backups import Backup, BackupOperation

    store.save(profile)
    events = []
    item = Backup(
        id="a" * 32, created_at=1700000000, kind="manual", version="0.1.0", revision="1234",
        size=2048, sha256="d" * 64, project="logwarden-" + "e" * 16, environment_digest="a" * 64,
    )
    destination = tmp_path / "copy.dump"

    async def run(service, operation, **options):
        events.append((operation, options))
        assert not service.allow_sudo and service.plan.server == profile.server
        assert service.plan.api_port == profile.api_port and service.plan.install_dir == profile.install_dir
        if operation == BackupOperation.RESTORE:
            return (item.model_copy(update={"id": "c" * 32, "kind": "safety"}),)
        return (item,) if operation == BackupOperation.CREATE else ()

    monkeypatch.setattr("logwarden.desktop.backups.BackupService.run", run)
    monkeypatch.setattr("logwarden.desktop.backups.filedialog.asksaveasfilename", lambda **kwargs: str(destination))
    click(desktop, "My servers")
    click(desktop, "Backups")
    phrase, = widgets(desktop.content, ttk.Entry)
    assert phrase.cget("show")
    for caption in ("Load backups", "Create backup", "Download"):
        click(desktop, caption)
        wait_for(desktop, lambda: not desktop.busy)
    assert events == [
        (BackupOperation.LIST, {}), (BackupOperation.CREATE, {}),
        (BackupOperation.DOWNLOAD, {"backup": item, "destination": destination}),
    ]
    click(desktop, "Restore")
    click(desktop, "Replace database")
    assert len(events) == 3
    code, = widgets(desktop.content, ttk.Entry)
    code.insert(0, item.id[-8:])
    click(desktop, "Replace database")
    wait_for(desktop, lambda: not desktop.busy)
    assert events[-1] == (BackupOperation.RESTORE, {"backup": item, "confirmation": item.id[-8:]})
    tree, = widgets(desktop.content, ttk.Treeview)
    assert len(tree.get_children()) == 2 and tree.selection() == ("c" * 32,)


@pytest.mark.parametrize("delete", [False, True])
def test_uninstall_keeps_profile_and_requires_confirmation(desktop, profile, store, monkeypatch, delete):
    from logwarden.deployment.uninstall import UninstallPreview

    store.save(profile)
    project = "logwarden-" + "a" * 16
    events = []

    async def preview(service):
        assert not service.allow_sudo and service.plan.server == profile.server
        events.append("preview")
        return UninstallPreview(service.plan, SimpleNamespace(project=project, version="0.1.0"), "f" * 64)

    async def remove(service, review, *, confirmation, delete_database):
        events.append((review.installation.project, confirmation, delete_database))

    monkeypatch.setattr("logwarden.desktop.uninstall.UninstallService.preview", preview)
    monkeypatch.setattr("logwarden.desktop.uninstall.UninstallService.remove", remove)
    click(desktop, "My servers")
    click(desktop, "Delete")
    click(desktop, "Uninstall from server…")
    phrase, = widgets(desktop.content, ttk.Entry)
    assert phrase.cget("show") and not events
    click(desktop, "Check installation")
    wait_for(desktop, lambda: not desktop.busy)
    purge, = widgets(desktop.content, ttk.Checkbutton)
    assert not purge.instate(["selected"])
    code, = widgets(desktop.content, ttk.Entry)
    click(desktop, "Uninstall LogWarden")
    assert events == ["preview"]
    code.insert(0, project)
    if delete:
        purge.invoke()
        assert not code.get()
        code.insert(0, project)
        click(desktop, "Uninstall LogWarden")
        assert events == ["preview"]
        code.insert(0, "DELETE ")
    click(desktop, "Uninstall LogWarden")
    wait_for(desktop, lambda: not desktop.busy)
    assert events == ["preview", (project, "DELETE " + project if delete else project, delete)]
    assert store.entries() == [profile] and profile.private_key.exists()
    assert profile.server.host in desktop.notice.get()


def test_manage_server_requires_confirmation_and_refreshes_health(desktop, profile, store, monkeypatch):
    from logwarden.deployment.service_control import ServiceAction, ServiceSnapshot
    from tests.deployment.test_service_control import HEALTHY, INVENTORY, MIGRATION, STOPPED

    store.save(profile)
    calls = []

    async def run(service, action, previous):
        assert service.plan.server == profile.server and not service.allow_sudo
        assert (previous is None) == (action == ServiceAction.STATUS)
        calls.append(action)
        state = STOPPED if action == ServiceAction.STOP else HEALTHY
        output = "\n".join((INVENTORY, state, MIGRATION))
        return ServiceSnapshot.parse(service.plan, SimpleNamespace(version="0.1.0"), output)

    monkeypatch.setattr("logwarden.desktop.server_dashboard.ServiceControl.run", run)
    click(desktop, "My servers")
    click(desktop, "Manage")
    phrase, = widgets(desktop.content, ttk.Entry)
    assert phrase.cget("show") and not calls
    click(desktop, "Check status")
    wait_for(desktop, lambda: not desktop.busy)
    tree, = widgets(desktop.content, ttk.Treeview)
    assert len(tree.get_children()) == 6 and tree.item("api", "values")[2] == "Healthy"
    assert tree.item("migrations", "values")[1] == "Completed"
    click(desktop, "Stop services")
    click(desktop, "Cancel")
    wait_for(desktop, lambda: not desktop.busy)
    assert calls == [ServiceAction.STATUS, ServiceAction.STATUS]
    click(desktop, "Stop services")
    click(desktop, "Confirm stop")
    wait_for(desktop, lambda: not desktop.busy)
    click(desktop, "Start services")
    assert calls[-1] == ServiceAction.STOP
    click(desktop, "Confirm start")
    wait_for(desktop, lambda: not desktop.busy)
    assert calls[-1] == ServiceAction.START
    click(desktop, "Connect")
    assert len(list(widgets(desktop.content, ttk.Entry))) == 3


def test_install_from_server_list_and_save_for_login(desktop, profile, store):
    from logwarden.deployment.schemas import DeploymentPlan

    click(desktop, "My servers")
    click(desktop, "Install on server")
    click(desktop, "‹  Back")
    click(desktop, "Add server")
    plan = DeploymentPlan(server=profile.server, version="0.1.0", install_dir=profile.install_dir, api_port=9000)
    desktop.servers.edit(plan=plan, private_key=profile.private_key)
    click(desktop, "Save and connect")
    saved, = store.entries()
    assert saved.server == profile.server and saved.private_key == profile.private_key
    assert saved.api_port == 9000 and saved.install_dir == profile.install_dir
    assert all(not entry.get() for entry in widgets(desktop.content, ttk.Entry))
