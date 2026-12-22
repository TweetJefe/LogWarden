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
from logwarden.deployment.state import STEPS, DeploymentState, DeploymentStatus, DeploymentStep, FailureCode
from logwarden.desktop.deployment_job import DeploymentJob, Prompt
from logwarden.desktop.deployment_progress import (
    CANCEL_NOTE, ERRORS, STAGES, completed_steps, describe, docker_text,
)
from logwarden.desktop.widgets import INK, MUTED, TEAL, field, text_panel
from logwarden.users.schemas import UserCreate

RED = "#a72e28"
WAIT = "#885000"


class SetupSteps:
    def __init__(self, parent, *, updating=False):
        frame = ttk.Frame(parent)
        frame.pack(fill="x", pady=(0, 6))
        self.labels = []
        steps = ("Connection", "Review", "Update" if updating else "Install", "Finish")
        for index, name in enumerate(steps):
            frame.columnconfigure(index, weight=1, uniform="steps")
            label = ttk.Label(frame, text=f"{index + 1}   {name}", anchor="center", padding=(4, 3))
            label.grid(row=0, column=index, sticky="ew", padx=(0, 3))
            self.labels.append(label)
        self.select(0)

    def select(self, active):
        for index, label in enumerate(self.labels):
            if index == active:
                label.configure(background=TEAL, foreground="white")
            elif index < active:
                label.configure(background="#d6ede7", foreground=TEAL)
            else:
                label.configure(background="#e7edec", foreground=MUTED)


def local_version():
    return tomllib.loads((SOURCE_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


def show_update(app, profile):
    app.screen("Update LogWarden", lambda: app.servers.show(profile.id))
    SetupSteps(app.content, updating=True)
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


def show_installation(app, *, back=None, previous=None, private_key=None):
    if app.busy:
        return
    app.screen("Install on server", back or app.connection)
    SetupSteps(app.content)
    target = previous.server if previous else None
    form = ttk.Frame(app.content)
    form.pack(fill="x")
    form.columnconfigure(1, weight=1)
    host = field(form, "Server", target.host if target else "")
    user = field(form, "SSH user", target.username if target else "")
    port = field(form, "SSH port", str(target.port) if target else "22")
    key = field(form, "Private key", str(private_key or Path.home() / ".ssh" / "id_ed25519"))

    def choose_key():
        path = filedialog.askopenfilename(parent=app.root, title="Select an SSH private key")
        if path:
            key.delete(0, "end")
            key.insert(0, path)

    ttk.Button(form, text="Browse…", command=choose_key).grid(row=3, column=2, padx=(8, 0))
    phrase = field(form, "Key passphrase", "")
    phrase.configure(show="•")
    directory = field(form, "Installation directory", previous.install_dir if previous else "/opt/logwarden")
    api_port = field(form, "API port", str(previous.api_port) if previous else "8000")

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
        try:
            path = Path(key.get().strip()).expanduser().absolute()
            valid_key = path.is_file()
        except (OSError, RuntimeError, ValueError):
            valid_key = False
        if not valid_key:
            app.notice.set("Select an SSH private key file.")
            return
        connector = AsyncSSHConnector(private_key=path, passphrase=SecretStr(phrase.get()) if phrase.get() else None)
        phrase.delete(0, "end")
        InstallationProgress(app, plan, SSHDeploymentEngine(connector), private_key=path, back=back)

    app.button("Check server", start, primary=True)
    app.notice.set("The server key must be in ~/.ssh/known_hosts. Installation starts only after confirmation.")
    host.focus_set()


class InstallationProgress:
    def __init__(self, app, plan, engine, *, private_key=None, profile=None, back=None):
        self.app = app
        self.private_key = private_key
        self.profile = profile
        self.back = back
        self.edit_requested = False
        self.edit_button = None
        self.updating = plan.update_existing
        app.screen("Update LogWarden" if self.updating else "Install LogWarden")
        self.steps = SetupSteps(app.content, updating=self.updating)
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
        self.bar.pack(fill="x", pady=(5, 7))
        self.actions = ttk.Frame(app.content)
        self.actions.pack(side="bottom", fill="x", pady=(10, 0))
        app.button("Cancel", self.cancel, self.actions)
        stages = ttk.Frame(app.content)
        stages.pack(side="left", fill="y", padx=(0, 20))
        self.rows = []
        for index, step in enumerate(STEPS):
            ttk.Label(stages, text=f"{index + 1}. {STAGES[step]}").grid(row=index, column=0, sticky="w", pady=1)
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
        if status in (DeploymentStatus.SUCCEEDED, DeploymentStatus.UP_TO_DATE):
            self.steps.select(3)
        elif state.step in (None, DeploymentStep.CONNECT):
            self.steps.select(0)
        elif state.step == DeploymentStep.DIAGNOSTICS:
            self.steps.select(1)
        else:
            self.steps.select(2)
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
            if not self.updating:
                self.edit_button = self.app.button("Edit settings", self.edit_settings, self.actions)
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

    def edit_settings(self):
        self.edit_requested = True
        self.cancel()

    def settings(self):
        show_installation(self.app, previous=self.state.plan, private_key=self.private_key, back=self.back)

    def reply(self, event, value):
        if self.edit_button is not None:
            self.edit_button.destroy()
            self.edit_button = None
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
        if self.edit_requested:
            self.settings()
            return
        if self.profile:
            self.app.button("My servers", lambda: self.app.servers.show(self.profile.id), self.actions)
            if self.state.status in (DeploymentStatus.SUCCEEDED, DeploymentStatus.UP_TO_DATE):
                self.app.button("Connect", lambda: self.app.servers.login(self.profile), self.actions, primary=True)
            return
        if self.back:
            self.app.button("My servers", self.back, self.actions)
        else:
            self.app.button("Back to sign-in", self.app.connection, self.actions)
        if self.state.status == DeploymentStatus.SUCCEEDED and self.private_key is not None:
            self.app.button(
                "Save server",
                lambda: self.app.servers.edit(plan=self.state.plan, private_key=self.private_key),
                self.actions, primary=True,
            )
        elif self.state.status != DeploymentStatus.SUCCEEDED:
            self.app.button("Installation settings", self.settings, self.actions)
