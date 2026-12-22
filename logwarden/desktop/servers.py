from pathlib import Path
from tkinter import filedialog, ttk

from pydantic import SecretStr, ValidationError

from logwarden.auth.schemas import LoginRequest
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.schemas import ServerTarget
from logwarden.deployment.ssh import AsyncSSHConnector
from logwarden.desktop.api import ApiError
from logwarden.desktop.deployment_progress import ERRORS
from logwarden.desktop.server_connection import ServerConnection
from logwarden.desktop.server_profiles import ProfileError, ServerProfile, ServerProfiles
from logwarden.desktop.widgets import field


class ServerManager:
    def __init__(self, app):
        self.app = app
        self.store = ServerProfiles()
        self.current = None
        self.timer = None

    def disconnect(self):
        if self.timer is not None:
            self.app.root.after_cancel(self.timer)
            self.timer = None
        if self.current is not None:
            self.current.close()
            self.current = None
        self.app.root.title("LogWarden")

    def show(self, selected=None):
        app = self.app
        self.disconnect()
        app.screen("My servers", app.connection)
        actions = ttk.Frame(app.content)
        actions.pack(side="bottom", fill="x", pady=(12, 0))
        try:
            profiles = self.store.entries()
        except ProfileError as exc:
            app.notice.set(str(exc))
            app.button("Refresh", self.show, actions)
            return
        setup = ttk.Frame(app.content)
        setup.pack(fill="x", pady=(0, 12))
        if not profiles:
            ttk.Label(setup, text="Set up your first server", style="Heading.TLabel").pack(anchor="w")
            ttk.Label(setup, wraplength=620, text=(
                "Install LogWarden on a Linux server over SSH, or add a profile for an existing installation."
            )).pack(anchor="w", pady=8)
            app.button("Install on server", self.install, actions, primary=True)
            app.button("Add server", self.edit, actions)
            return
        ttk.Label(setup, text="Saved connections", style="Heading.TLabel").pack(side="left", expand=True, anchor="w")
        app.button("Add", self.edit, setup)
        app.button("Install on server", self.install, setup)
        frame = ttk.Frame(app.content)
        frame.pack(fill="both", expand=True)
        tree = ttk.Treeview(frame, columns=("name", "target", "ssh", "api"), show="headings", selectmode="browse")
        for key, title, size in (
            ("name", "Name", 190), ("target", "User and host", 270),
            ("ssh", "SSH", 70), ("api", "API", 70),
        ):
            tree.heading(key, text=title)
            tree.column(key, width=size, minwidth=55)
        scroll = ttk.Scrollbar(frame, command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        tree.pack(fill="both", expand=True)
        by_id = {str(item.id): item for item in profiles}
        for key, item in by_id.items():
            target = item.server
            tree.insert("", "end", iid=key, values=(item.name, f"{target.username}@{target.host}", target.port, item.api_port))
        initial = str(selected) if str(selected) in by_id else next(iter(by_id))
        tree.selection_set(initial)
        tree.focus(initial)
        tree.see(initial)

        def choose(action):
            if tree.selection():
                action(by_id[tree.selection()[0]])

        tree.bind("<Return>", lambda event: choose(self.login))
        tree.bind("<Double-1>", lambda event: choose(self.login) if tree.identify_row(event.y) else None)
        app.button("Connect", lambda: choose(self.login), actions, primary=True)
        app.button("Manage", lambda: choose(self.manage), actions)
        app.button("Edit", lambda: choose(self.edit), actions)
        app.button("Update", lambda: choose(self.update), actions)
        app.button("Backups", lambda: choose(self.backups), actions)
        app.button("Delete", lambda: choose(self.remove), actions)
        for button in actions.winfo_children():
            button.configure(width=0)

    def install(self):
        from logwarden.desktop.deployment import show_installation

        show_installation(self.app, back=self.show)

    def manage(self, profile):
        from logwarden.desktop.server_dashboard import ServerDashboard

        ServerDashboard(self.app, profile).open()

    def backups(self, profile):
        from logwarden.desktop.backups import Backups

        Backups(self.app, profile).open()

    def update(self, profile):
        from logwarden.desktop.deployment import show_update

        show_update(self.app, profile)

    def edit(self, profile=None, *, plan=None, private_key=None):
        app = self.app
        source = profile or plan
        target = source.server if source else None
        title = "Save installed server" if plan else "Server settings" if profile else "Add server"
        app.screen(title, self.show)
        if plan:
            from logwarden.desktop.deployment import SetupSteps

            SetupSteps(app.content).select(3)
        form = ttk.Frame(app.content)
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)
        name = field(form, "Name", profile.name if profile else (target.host[:80] if target else ""))
        host = field(form, "Server", target.host if target else "")
        username = field(form, "SSH user", target.username if target else "")
        port = field(form, "SSH port", str(target.port) if target else "22")
        path = profile.private_key if profile else private_key or Path.home() / ".ssh" / "id_ed25519"
        key = field(form, "Private key", str(path))

        def choose_key():
            value = filedialog.askopenfilename(parent=app.root, title="Select an SSH private key")
            if value:
                key.delete(0, "end")
                key.insert(0, value)

        ttk.Button(form, text="Browse…", command=choose_key).grid(row=4, column=2, padx=(8, 0))
        directory = field(form, "Installation directory", source.install_dir if source else "/opt/logwarden")
        api = field(form, "API port", str(source.api_port) if source else "8000")

        def save(connect=False):
            try:
                target = ServerTarget(host=host.get().strip(), username=username.get().strip(), port=int(port.get()))
                item = ServerProfile(
                    name=name.get(), server=target, api_port=int(api.get()), install_dir=directory.get(),
                    private_key=Path(key.get().strip()).expanduser(), **({"id": profile.id} if profile else {}),
                )
                self.store.save(item, previous=profile)
            except (ValueError, RuntimeError):
                app.notice.set("Check the name, address, username, absolute paths, and port numbers.")
                return
            except ProfileError as exc:
                app.notice.set(str(exc))
                return
            if connect:
                self.login(item)
            else:
                self.show(item.id)

        actions = ttk.Frame(app.content)
        actions.pack(anchor="w", pady=(12, 0))
        app.button("Save", save, actions, primary=plan is None)
        if plan is not None:
            app.button("Save and connect", lambda: save(True), actions, primary=True)
        app.notice.set("Settings and the key path are saved on this computer. Enter passwords when connecting.")
        name.focus_set()

    def remove(self, profile):
        app = self.app
        app.screen("What do you want to remove?", lambda: self.show(profile.id))
        ttk.Label(app.content, text=f"{profile.name} · {profile.server.host}", wraplength=620).pack(anchor="w")
        ttk.Label(app.content, text="Removing the profile affects only this computer. The server will keep running.").pack(
            anchor="w", pady=8,
        )

        def confirm():
            try:
                self.store.remove(profile)
            except ProfileError as exc:
                app.notice.set(str(exc))
                return
            self.show()

        def uninstall():
            from logwarden.desktop.uninstall import Uninstall

            Uninstall(app, profile).open()

        app.button("Remove profile", confirm).configure(style="Danger.TButton")
        ttk.Separator(app.content).pack(fill="x", pady=16)
        ttk.Label(app.content, wraplength=620, text=(
            "Uninstalling LogWarden will interrupt access for the entire team. "
            "The profile will stay on this computer. You can create a backup first."
        )).pack(anchor="w")
        actions = ttk.Frame(app.content)
        actions.pack(anchor="w", pady=12)
        app.button("Backups", lambda: self.backups(profile), actions)
        app.button("Uninstall from server…", uninstall, actions).configure(style="Danger.TButton")

    def login(self, profile, message=""):
        app = self.app
        self.disconnect()
        app.screen("Sign in over SSH", lambda: self.show(profile.id))
        target = profile.server
        ttk.Label(app.content, wraplength=620, text=(
            f"{profile.name} · {target.username}@{target.host} · SSH {target.port} · API {profile.api_port}"
        )).pack(anchor="w")
        phrase = app.entry("SSH key passphrase (optional)")
        phrase.configure(show="•")
        username = app.entry("LogWarden username")
        password = app.entry("LogWarden password")
        password.configure(show="•")
        actions = ttk.Frame(app.content)
        actions.pack(anchor="w", pady=(12, 0))

        def start(check=False):
            if app.busy:
                return
            try:
                credentials = None if check else LoginRequest(username=username.get().strip(), password=password.get())
            except ValidationError:
                app.notice.set("Enter your LogWarden username and password.")
                return
            connector = AsyncSSHConnector(
                private_key=profile.private_key, passphrase=SecretStr(phrase.get()) if phrase.get() else None,
            )
            phrase.delete(0, "end")
            password.delete(0, "end")
            self.connect(ServerConnection(profile, connector, credentials))

        app.button("Sign in", start, actions, primary=True)
        app.button("Test connection", lambda: start(True), actions)
        password.bind("<Return>", lambda event: start())
        username.focus_set()
        app.notice.set(message or "The server key is verified against ~/.ssh/known_hosts.")

    def connect(self, connection):
        app = self.app
        self.disconnect()
        self.current = connection
        app.busy = True
        app.notice.set("Connecting over SSH and checking the API…")
        future = app.pool.submit(connection.run)
        profile = connection.profile

        def poll():
            if self.current is not connection:
                return
            self.timer = None
            if future.done():
                try:
                    future.result()
                except SSHError as exc:
                    message = ERRORS[exc.code]
                except ApiError as exc:
                    message = str(exc)
                except Exception:
                    message = "Connection failed. Check the server settings and SSH key."
                else:
                    message = "Connection verified. The API and database are accessible over SSH."
                if app.api is not None:
                    app.connection()
                    message = "SSH connection lost. Sign in again."
                self.login(profile, message)
                return
            if connection.ready.done() and app.api is None:
                app.root.title(f"LogWarden · {profile.name}")
                app.connected(connection.ready.result())
            self.timer = app.root.after(200 if app.api is not None else 60, poll)

        poll()
