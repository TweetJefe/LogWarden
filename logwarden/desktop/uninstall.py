import asyncio
from tkinter import ttk

from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.state import FailureCode
from logwarden.deployment.uninstall import UNKNOWN, UninstallError, UninstallService
from logwarden.desktop.api import ApiError
from logwarden.desktop.deployment_progress import ERRORS
from logwarden.desktop.maintenance import ServerMaintenance


class Uninstall(ServerMaintenance):
    def open(self):
        self.header("Uninstall LogWarden from server", self.leave)
        ttk.Label(self.app.content, wraplength=620, text=(
            "LogWarden will check the installation over SSH. Services and data will remain unchanged "
            "until you confirm on the next screen."
        )).pack(anchor="w")

        def start(connector, plan, allow_sudo):
            self.service = UninstallService(connector, plan, allow_sudo=allow_sudo)
            self.request(self.service.preview, self.confirm, "Checking the installation and Docker resources…")

        self.connection_form("Check installation", start)

    def confirm(self, preview):
        app = self.app
        self.header("Confirm uninstall", self.leave)
        installed = preview.installation
        ttk.Label(app.content, wraplength=620, text=(
            f"LogWarden {installed.version} · {installed.project}\n"
            "Six containers, the Redis queue, and the project network will be removed. "
            "Database and key backups, logs, repositories, images, and release files will remain. "
            "No new backup will be created automatically."
        )).pack(anchor="w")
        purge = ttk.Checkbutton(app.content, text="Also permanently delete the PostgreSQL database and .env file")
        purge.state(["!selected"])
        purge.pack(anchor="w", pady=(10, 4))
        prompt = ttk.Label(app.content, wraplength=620)
        prompt.pack(anchor="w")
        code = ttk.Entry(app.content, width=52)
        code.pack(anchor="w", pady=(6, 0))

        def update():
            delete = purge.instate(["selected"])
            code.delete(0, "end")
            result = "The database and .env will be deleted." if delete else "The database and .env will be kept for reinstallation."
            prompt.configure(text=f"{result}\nTo confirm, enter {preview.phrase(delete)}")
            code.focus_set()

        def remove():
            if app.busy:
                return
            delete = purge.instate(["selected"])
            confirmation = code.get()
            if confirmation != preview.phrase(delete):
                app.notice.set("Confirmation text does not match.")
                return
            service = self.service
            self.header("Uninstalling LogWarden", self.leave)
            choice = "The database and .env will be deleted." if delete else "The database and .env will be kept."
            ttk.Label(app.content, wraplength=620, text=f"{installed.project} · {choice}").pack(anchor="w")

            def done(_):
                self.leave()
                result = "Database and .env deleted." if delete else "Database and .env retained."
                app.notice.set(f"LogWarden uninstalled from {self.profile.server.host}. {result} Server profile retained.")

            self.request(
                lambda: service.remove(preview, confirmation=confirmation, delete_database=delete),
                done, "Uninstalling LogWarden from the server. Keep the app open…",
            )

        purge.configure(command=update)
        update()
        app.button("Uninstall LogWarden", remove).configure(style="Danger.TButton")

    def request(self, operation, done, message):
        def work():
            try:
                return asyncio.run(operation())
            except SSHError as error:
                if error.code == FailureCode.DOCKER_CONFIRMATION_REQUIRED:
                    raise ApiError("Allow sudo when connecting to access Docker.") from None
                raise ApiError(ERRORS[error.code]) from None
            except UninstallError as error:
                raise ApiError(str(error)) from None
            except Exception:
                raise ApiError(UNKNOWN) from None

        self.app.request(work, done)
        self.app.notice.set(message)
