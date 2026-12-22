import asyncio
from datetime import datetime
from tkinter import ttk

from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.service_control import (
    UNKNOWN, ContainerStatus, ServiceAction, ServiceControl, ServiceError, ServiceSnapshot,
)
from logwarden.deployment.state import FailureCode
from logwarden.desktop.api import ApiError
from logwarden.desktop.deployment_progress import ERRORS
from logwarden.desktop.maintenance import ServerMaintenance
from logwarden.desktop.widgets import MUTED, TEAL

NAMES = {
    "api": "API", "postgres": "PostgreSQL", "redis": "Redis",
    "worker": "Worker", "beat": "Scheduler", "migrations": "Migrations",
}
PROGRESS = {
    ServiceAction.STATUS: "Checking Docker services over SSH…",
    ServiceAction.START: "Starting services and waiting for health checks. Keep the app open…",
    ServiceAction.STOP: "Stopping services. Keep the app open…",
}


def service_row(item: ContainerStatus):
    if item.ready:
        return ("Completed", "Exit 0", "ready") if item.name == "migrations" else ("Running", "Healthy", "ready")
    if item.stopped:
        if item.state == "created":
            return "Not started", "—", "idle"
        return "Stopped", f"Exit {item.exit_code}", "warning" if item.exit_code else "idle"
    return item.state.title(), item.health.title() if item.health != "none" else "—", "warning"


class ServerDashboard(ServerMaintenance):
    def open(self):
        self.header("Manage server", self.leave)
        ttk.Label(self.app.content, wraplength=620, text=(
            "Check the installed version and container health over SSH. "
            "Starting or stopping services requires a separate confirmation."
        )).pack(anchor="w")

        def connect(connector, plan, allow_sudo):
            self.service = ServiceControl(connector, plan, allow_sudo=allow_sudo)
            self.request()

        self.connection_form("Check status", connect)

    def show(self, snapshot: ServiceSnapshot):
        app = self.app
        self.header("Manage server", self.leave)
        summary = ttk.Frame(app.content)
        summary.pack(fill="x", pady=(0, 4))
        if snapshot.ready:
            label, color = "All services healthy", TEAL
        elif snapshot.stopped and snapshot.containers[-1].ready:
            label, color = "Services stopped", MUTED
        else:
            label, color = "Needs attention", "#885000"
        ttk.Label(summary, text=label, style="Heading.TLabel", foreground=color).pack(side="left")
        version = snapshot.installation.version
        ttk.Label(summary, text=f"LogWarden {version}   ·   Checked {datetime.now():%H:%M:%S}",
                  style="Muted.TLabel").pack(side="right")
        actions = ttk.Frame(app.content)
        actions.pack(side="bottom", fill="x", pady=(10, 0))
        table = ttk.Frame(app.content)
        table.pack(fill="both", expand=True)
        ttk.Style(table).configure("Services.Treeview", rowheight=23)
        tree = ttk.Treeview(
            table, columns=("service", "state", "health"), show="headings", height=6, style="Services.Treeview",
        )
        scroll = ttk.Scrollbar(table, command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        for key, title, size in (("service", "Service", 220), ("state", "State", 180), ("health", "Health / exit", 150)):
            tree.heading(key, text=title, anchor="w")
            tree.column(key, width=size, minwidth=80)
        for tag, foreground in (("ready", TEAL), ("idle", MUTED), ("warning", "#885000")):
            tree.tag_configure(tag, foreground=foreground)
        for item in snapshot.containers:
            state, health, tag = service_row(item)
            tree.insert("", "end", iid=item.name, values=(NAMES[item.name], state, health), tags=(tag,))
        tree.pack(fill="both", expand=True)
        app.button("Refresh", self.request, actions)
        if snapshot.ready:
            app.button("Connect", lambda: self.navigate(app.servers.login), actions, primary=True)
        if snapshot.can_start:
            app.button("Start services", lambda: self.confirm(ServiceAction.START, snapshot), actions, primary=True)
        if snapshot.can_stop:
            app.button("Stop services", lambda: self.confirm(ServiceAction.STOP, snapshot), actions).configure(
                style="Danger.TButton",
            )
        app.button("Backups", lambda: self.navigate(app.servers.backups), actions)
        app.button("Update", lambda: self.navigate(app.servers.update), actions)
        for button in actions.winfo_children():
            button.configure(width=0)
        if not snapshot.containers[-1].ready:
            app.notice.set("Migrations did not complete successfully. Check the migration logs before starting.")

    def navigate(self, action):
        if not self.app.busy:
            self.service = None
            action(self.profile)

    def confirm(self, action: ServiceAction, snapshot: ServiceSnapshot):
        if self.app.busy:
            return
        app = self.app
        stopping = action == ServiceAction.STOP
        self.header("Stop services?" if stopping else "Start services?", self.leave)
        message = (
            "The API, worker, scheduler, Redis and PostgreSQL will stop for everyone. "
            "This may interrupt active investigations. Containers, the database and backups will be kept."
            if stopping else
            "PostgreSQL and Redis will start first, followed by the API, worker and scheduler. "
            "Monitoring and queued investigations may resume, including paid model requests."
        )
        ttk.Label(app.content, text=message, wraplength=620).pack(anchor="w")
        actions = ttk.Frame(app.content)
        actions.pack(anchor="w", pady=16)
        app.button("Cancel", self.request, actions)
        button = app.button("Confirm stop" if stopping else "Confirm start",
                            lambda: self.request(action, snapshot), actions, primary=not stopping)
        if stopping:
            button.configure(style="Danger.TButton")

    def request(self, action=ServiceAction.STATUS, snapshot=None):
        app = self.app
        if app.busy:
            return
        service = self.service

        def work():
            try:
                return asyncio.run(service.run(action, snapshot))
            except SSHError as error:
                if error.code == FailureCode.DOCKER_CONFIRMATION_REQUIRED:
                    raise ApiError("Allow sudo when connecting to access Docker.") from None
                raise ApiError(ERRORS[error.code]) from None
            except ServiceError as error:
                raise ApiError(str(error)) from None
            except Exception:
                raise ApiError(UNKNOWN) from None

        if snapshot is not None:
            self.header("Manage server", self.leave)
            ttk.Label(app.content, text="Refresh to check the latest container status.").pack(anchor="w")
            app.button("Refresh", self.request)
        app.request(work, self.show)
        app.notice.set(PROGRESS[action])
