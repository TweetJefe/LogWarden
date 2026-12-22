import tomllib
from pathlib import Path
from queue import Empty
from tkinter import filedialog, ttk

from pydantic import SecretStr, ValidationError

from logwarden.deployment.bundle import SOURCE_ROOT
from logwarden.deployment.docker_install import DockerRequest
from logwarden.deployment.engine import SSHDeploymentEngine
from logwarden.deployment.schemas import DeploymentPlan, ServerTarget
from logwarden.deployment.ssh import AsyncSSHConnector
from logwarden.deployment.state import STEPS, DeploymentState, DeploymentStatus, FailureCode
from logwarden.desktop.deployment_job import DeploymentJob, Prompt
from logwarden.desktop.deployment_progress import (
    CANCEL_NOTE, ERRORS, STAGES, completed_steps, describe, docker_text,
)
from logwarden.desktop.widgets import INK, MUTED, TEAL, field, text_panel
from logwarden.users.schemas import UserCreate

RED = "#a72e28"
WAIT = "#885000"


def local_version():
    return tomllib.loads((SOURCE_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


def show_update(app, profile):
    app.screen("Update LogWarden", lambda: app.servers.show(profile.id))
    try:
        version = local_version()
        plan = DeploymentPlan(
            server=profile.server, version=version, install_dir=profile.install_dir,
            api_port=profile.api_port, update_existing=True,
        )
    except (OSError, ValueError, KeyError, TypeError):
        app.notice.set("Check profile settings and the project version in pyproject.toml.")
        return
    target = profile.server
    ttk.Label(app.content, text=profile.name, style="Heading.TLabel").pack(anchor="w")
    ttk.Label(app.content, wraplength=620, text=(
        f"{target.username}@{target.host} · SSH {target.port} · API {plan.api_port}\n"
        f"Directory · {plan.install_dir}\nLocal source version · {version}"
    )).pack(anchor="w", pady=8)
    phrase = app.entry("SSH key passphrase (optional)")
    phrase.configure(show="•")

    def start():
        connector = AsyncSSHConnector(
            private_key=profile.private_key, passphrase=SecretStr(phrase.get()) if phrase.get() else None,
        )
        phrase.delete(0, "end")
        InstallationProgress(app, plan, SSHDeploymentEngine(connector), profile=profile)

    app.button("Check for updates", start, primary=True)
    app.notice.set("LogWarden will check the installation and compare versions. You will be asked to confirm the update.")


def show_installation(app):
    if app.busy:
        return
    app.screen("Install on server", app.connection)
    form = ttk.Frame(app.content)
    form.pack(fill="x")
    form.columnconfigure(1, weight=1)
    host = field(form, "Server", "")
    user = field(form, "SSH user", "")
    port = field(form, "SSH port", "22")
    key = field(form, "Private key", str(Path.home() / ".ssh" / "id_ed25519"))

    def choose_key():
        path = filedialog.askopenfilename(parent=app.root, title="Select an SSH private key")
        if path:
            key.delete(0, "end")
            key.insert(0, path)

    ttk.Button(form, text="Browse…", command=choose_key).grid(row=3, column=2, padx=(8, 0))
    phrase = field(form, "Key passphrase", "")
    phrase.configure(show="•")
    directory = field(form, "Installation directory", "/opt/logwarden")
    api_port = field(form, "API port", "8000")

    def start():
        try:
            version = local_version()
        except (OSError, ValueError, KeyError, TypeError):
            app.notice.set(ERRORS[FailureCode.BUNDLE_INVALID])
            return
        try:
            server = ServerTarget(host=host.get().strip(), username=user.get().strip(), port=int(port.get()))
            plan = DeploymentPlan(
                server=server, version=version, install_dir=directory.get().strip(), api_port=int(api_port.get()),
            )
        except ValueError:
            app.notice.set("Check the address, username, absolute path, and ports. Use a different number for each port.")
            return
        path = Path(key.get().strip())
        try:
            valid_key = path.is_file()
        except (OSError, ValueError):
            valid_key = False
        if not valid_key:
            app.notice.set("Select an SSH private key file.")
            return
        connector = AsyncSSHConnector(private_key=path, passphrase=SecretStr(phrase.get()) if phrase.get() else None)
        phrase.delete(0, "end")
        InstallationProgress(app, plan, SSHDeploymentEngine(connector), private_key=path.absolute())

    app.button("Check server", start, primary=True)
    app.notice.set("The server key must be in ~/.ssh/known_hosts. Installation starts only after confirmation.")
    host.focus_set()


class InstallationProgress:
    def __init__(self, app, plan, engine, *, private_key=None, profile=None):
        self.app = app
        self.private_key = private_key
        self.profile = profile
        self.updating = plan.update_existing
        app.screen("Update LogWarden" if self.updating else "Install LogWarden")
        self.job = DeploymentJob()
        app.deployment_job = self.job
        app.busy = True
        server = plan.server
        header = ttk.Frame(app.content)
        header.pack(fill="x")
        self.counter = ttk.Label(header)
        self.counter.pack(side="right")
        ttk.Label(header, text=f"{server.username}@{server.host} · SSH {server.port} · API {plan.api_port}",
                  style="Muted.TLabel").pack(side="left", fill="x", expand=True)
        self.bar = ttk.Progressbar(app.content, maximum=len(STEPS))
        self.bar.pack(fill="x", pady=(8, 14))
        self.actions = ttk.Frame(app.content)
        self.actions.pack(side="bottom", fill="x", pady=(10, 0))
        app.button("Cancel", self.cancel, self.actions)
        stages = ttk.Frame(app.content)
        stages.pack(side="left", fill="y", padx=(0, 20))
        self.rows = []
        for index, step in enumerate(STEPS):
            ttk.Label(stages, text=f"{index + 1}. {STAGES[step]}").grid(row=index, column=0, sticky="w", pady=3)
            label = ttk.Label(stages, width=13, anchor="e")
            label.grid(row=index, column=1, padx=(8, 0))
            self.rows.append(label)
        self.panel = ttk.Frame(app.content)
        self.panel.pack(fill="both", expand=True)
        self.render(DeploymentState(plan=plan))
        self.future = app.pool.submit(self.job.run, engine, plan)
        self.poll()

    def detail(self, title, body, color=INK):
        for widget in self.panel.winfo_children():
            widget.destroy()
        ttk.Label(self.panel, text=title, style="Heading.TLabel", foreground=color).pack(anchor="w")
        text = text_panel(self.panel, self.app.family)
        text.configure(width=1, height=2)
        text.insert("end", body)
        text.configure(state="disabled")

    def render(self, state, *, waiting=False):
        self.state = state
        count = completed_steps(state)
        if state.status == DeploymentStatus.UP_TO_DATE:
            self.counter.configure(text="Check complete")
        else:
            self.counter.configure(text=f"{count} of {len(STEPS)} complete")
        self.bar.configure(value=len(STEPS) if state.status == DeploymentStatus.UP_TO_DATE else count)
        status = state.status
        title, current, color = {
            DeploymentStatus.PENDING: ("Preparing", "Waiting", MUTED),
            DeploymentStatus.RUNNING: (STAGES.get(state.step), "In progress", INK),
            DeploymentStatus.AWAITING_CONFIRMATION: ("Check results", "Confirm", WAIT),
            DeploymentStatus.AWAITING_ADMIN: ("First administrator", "Input required", WAIT),
            DeploymentStatus.CANCELLED: ("Installation cancelled", "Cancelled", MUTED),
            DeploymentStatus.FAILED: ("Installation failed", "Failed", RED),
            DeploymentStatus.UP_TO_DATE: ("Up to date", "Done", TEAL),
            DeploymentStatus.SUCCEEDED: ("Installation complete", "Done", TEAL),
        }[status]
        if self.updating:
            title = {
                DeploymentStatus.CANCELLED: "Update cancelled",
                DeploymentStatus.FAILED: "Update failed",
                DeploymentStatus.SUCCEEDED: "Update complete",
            }.get(status, title)
        if waiting:
            current, color = "Confirm", WAIT
        for index, row in enumerate(self.rows):
            if index < count:
                row.configure(text="Done", foreground=TEAL)
            elif STEPS[index] == state.step:
                row.configure(text=current, foreground=color)
            else:
                row.configure(text="—", foreground=MUTED)
        self.detail(title, describe(state), color)

    def prompt(self, event):
        request = event.request
        if isinstance(request, DockerRequest):
            self.render(self.state, waiting=True)
            self.detail("Docker permissions", docker_text(request), WAIT)
            label = "Allow"
        elif request.status == DeploymentStatus.AWAITING_ADMIN:
            self.render(request)
            self.admin_form(event)
            return
        else:
            self.render(request)
            label = "Update" if self.updating else "Install"
        self.accept = self.app.button(label, lambda: self.reply(event, True), self.actions, primary=True)

    def admin_form(self, event):
        for widget in self.panel.winfo_children():
            widget.destroy()
        ttk.Label(self.panel, text="First administrator", style="Heading.TLabel").pack(anchor="w")
        form = ttk.Frame(self.panel)
        form.pack(fill="x", pady=8)
        form.columnconfigure(1, weight=1)
        name = field(form, "Username", "")
        password = field(form, "Password", "")
        repeat = field(form, "Confirm password", "")
        for entry in (password, repeat):
            entry.configure(show="•")
        name.focus_set()
        self.app.notice.set("Use 3–64 characters (a–z, digits, and _) for the username and 15–128 characters for the password.")

        def submit():
            if password.get() != repeat.get():
                self.app.notice.set("Passwords do not match.")
                return
            try:
                data = UserCreate(username=name.get().strip(), password=password.get())
            except ValidationError:
                self.app.notice.set("Check the username (3–64 characters using a–z, digits, and _) and password length (15–128).")
                return
            password.delete(0, "end")
            repeat.delete(0, "end")
            self.reply(event, data)

        self.accept = self.app.button("Create administrator", submit, self.actions, primary=True)

    def reply(self, event, value):
        self.accept.destroy()
        self.app.notice.set("")
        if self.state.status == DeploymentStatus.AWAITING_ADMIN:
            self.render(self.state.resume_bootstrap())
        elif self.state.status == DeploymentStatus.AWAITING_CONFIRMATION:
            self.detail("Confirmed", "Preparing Docker.")
        else:
            self.render(self.state)
        if not event.reply.done():
            event.reply.set_result(value)

    def cancel(self):
        self.job.cancel()
        for button in self.actions.winfo_children():
            button.configure(state="disabled")
        self.detail("Stopping operation", CANCEL_NOTE)
        self.app.notice.set("")

    def poll(self):
        if self.app.deployment_job is not self.job:
            return
        done = self.future.done()
        while True:
            try:
                event = self.job.events.get_nowait()
            except Empty:
                break
            if isinstance(event, Prompt):
                if not self.job.stopping.is_set() and not event.reply.done():
                    self.prompt(event)
            else:
                self.render(event)
        if not done:
            self.app.timer = self.app.root.after(70, self.poll)
            return
        self.app.timer = None
        self.app.deployment_job = None
        self.app.busy = False
        self.app.notice.set("")
        for button in self.actions.winfo_children():
            button.destroy()
        try:
            result = self.future.result()
        except Exception:
            if self.state.step is not None:
                self.rows[STEPS.index(self.state.step)].configure(text="Failed", foreground=RED)
            self.detail("Failed", "Could not complete the operation. Check the server status.", RED)
        else:
            if result is not None:
                self.render(result)
            elif self.state.status in {
                DeploymentStatus.PENDING, DeploymentStatus.RUNNING,
                DeploymentStatus.AWAITING_ADMIN, DeploymentStatus.AWAITING_CONFIRMATION,
            }:
                self.render(self.state.cancel())
        if self.profile:
            self.app.button("My servers", lambda: self.app.servers.show(self.profile.id), self.actions)
            if self.state.status in (DeploymentStatus.SUCCEEDED, DeploymentStatus.UP_TO_DATE):
                self.app.button("Connect", lambda: self.app.servers.login(self.profile), self.actions, primary=True)
            return
        self.app.button("Back to sign-in", self.app.connection, self.actions)
        if self.state.status == DeploymentStatus.SUCCEEDED and self.private_key is not None:
            self.app.button(
                "Save server",
                lambda: self.app.servers.edit(plan=self.state.plan, private_key=self.private_key),
                self.actions, primary=True,
            )
        elif self.state.status != DeploymentStatus.SUCCEEDED:
            self.app.button("Installation settings", lambda: show_installation(self.app), self.actions)
