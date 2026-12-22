from tkinter import ttk

from pydantic import SecretStr

from logwarden.deployment.schemas import DeploymentPlan
from logwarden.deployment.ssh import AsyncSSHConnector


class ServerMaintenance:
    def __init__(self, app, profile):
        self.app = app
        self.profile = profile
        self.service = None

    def leave(self):
        if not self.app.busy:
            self.service = None
            self.app.servers.show(self.profile.id)

    def header(self, title, back):
        app = self.app
        app.screen(title, lambda: None if app.busy else back())
        server = self.profile.server
        ttk.Label(app.content, wraplength=620, text=(
            f"{self.profile.name} · {server.username}@{server.host}:{server.port} · {self.profile.install_dir}"
        )).pack(anchor="w", pady=(0, 10))

    def connection_form(self, caption, start):
        app = self.app
        phrase = app.entry("SSH key passphrase (optional)")
        phrase.configure(show="•")
        sudo = ttk.Checkbutton(app.content, text="Allow sudo for Docker if needed")
        sudo.state(["!selected"])
        sudo.pack(anchor="w", pady=(12, 0))

        def connect():
            if app.busy:
                return
            try:
                plan = DeploymentPlan(
                    server=self.profile.server, api_port=self.profile.api_port, install_dir=self.profile.install_dir,
                    version="installed", update_existing=True,
                )
                connector = AsyncSSHConnector(
                    private_key=self.profile.private_key, passphrase=SecretStr(phrase.get()) if phrase.get() else None,
                )
            except ValueError:
                app.notice.set("Check SSH settings and ports in the profile.")
                return
            phrase.delete(0, "end")
            start(connector, plan, sudo.instate(["selected"]))

        app.button(caption, connect, primary=True)
        phrase.bind("<Return>", lambda event: connect())
        phrase.focus_set()
