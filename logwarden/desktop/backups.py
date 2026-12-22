import asyncio
from datetime import UTC, datetime
from pathlib import Path
from tkinter import filedialog, ttk

from logwarden.deployment.backups import Backup, BackupError, BackupOperation, BackupService
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.state import FailureCode
from logwarden.desktop.api import ApiError
from logwarden.desktop.deployment_progress import ERRORS
from logwarden.desktop.maintenance import ServerMaintenance


def timestamp(backup: Backup) -> str:
    return datetime.fromtimestamp(backup.created_at, UTC).strftime("%Y-%m-%d %H:%M:%S")


class Backups(ServerMaintenance):
    def __init__(self, app, profile):
        super().__init__(app, profile)
        self.items = ()

    def open(self):
        app = self.app
        self.header("Backups", self.leave)
        ttk.Label(app.content, wraplength=620, text=(
            "PostgreSQL backups are stored on the server. The .env file is saved separately. "
            "Backups exclude source log files and Redis data."
        )).pack(anchor="w")

        def start(connector, plan, allow_sudo):
            self.service = BackupService(connector, plan, allow_sudo=allow_sudo)
            self.run(BackupOperation.LIST)

        self.connection_form("Load backups", start)

    def show(self, selected=None):
        app = self.app
        self.header("Backups", self.leave)
        actions = ttk.Frame(app.content)
        actions.pack(side="bottom", fill="x", pady=(12, 0))
        ttk.Label(app.content, text="The downloaded file contains team data. Store it in a secure location.",
                  wraplength=620).pack(anchor="w", pady=(0, 8))
        frame = ttk.Frame(app.content)
        frame.pack(fill="both", expand=True)
        tree = ttk.Treeview(frame, columns=("time", "kind", "version", "size", "id"), show="headings", selectmode="browse")
        for key, title, width in (
            ("time", "Created (UTC)", 166), ("kind", "Type", 124), ("version", "Version", 80),
            ("size", "Size (KiB)", 100), ("id", "ID", 90),
        ):
            tree.heading(key, text=title)
            tree.column(key, width=width, minwidth=50)
        scroll = ttk.Scrollbar(frame, command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        tree.pack(fill="both", expand=True)
        by_id = {item.id: item for item in self.items}
        for item in self.items:
            kind = "Manual" if item.kind == "manual" else "Pre-restore"
            tree.insert("", "end", iid=item.id, values=(
                timestamp(item), kind, item.version, (item.size + 1023) // 1024, item.id[-8:],
            ))
        if by_id:
            key = selected if selected in by_id else self.items[0].id
            tree.selection_set(key)
            tree.see(key)
        else:
            app.notice.set("No backups on this server yet.")

        def choose(action):
            if app.busy:
                return
            if tree.selection():
                action(by_id[tree.selection()[0]])
            else:
                app.notice.set("Select a backup first.")

        app.button("Create backup", lambda: self.run(BackupOperation.CREATE), actions, primary=True)
        app.button("Refresh", lambda: self.run(BackupOperation.LIST), actions)
        app.button("Download", lambda: choose(self.download), actions)
        app.button("Restore", lambda: choose(self.confirm), actions)

    def download(self, item):
        path = filedialog.asksaveasfilename(
            parent=self.app.root, title="Save PostgreSQL backup", defaultextension=".dump",
            initialfile=f"logwarden-{item.id}.dump", confirmoverwrite=False,
        )
        if path:
            self.run(BackupOperation.DOWNLOAD, backup=item, destination=Path(path))

    def confirm(self, item):
        app = self.app
        self.header("Replace the live database?", lambda: self.show(item.id))
        ttk.Label(app.content, wraplength=620, text=(
            f"Backup from {timestamp(item)} UTC · LogWarden {item.version} · schema {item.revision}\n\n"
            "Services will stop briefly. A safety backup will preserve more recent changes. "
            "All sessions will end. Running and queued investigations will be cancelled. "
            "Automatic investigations will be disabled. Sign in with the password from the backup and check your limits."
        )).pack(anchor="w")
        code = app.entry(f"Enter backup ID {item.id[-8:]} to confirm")

        def restore():
            confirmation = code.get()
            if confirmation != item.id[-8:]:
                app.notice.set("Backup ID does not match.")
                return
            code.delete(0, "end")
            self.run(BackupOperation.RESTORE, backup=item, confirmation=confirmation)

        app.button("Replace database", restore).configure(style="Danger.TButton")
        code.focus_set()

    def run(self, operation, **options):
        app = self.app
        if app.busy:
            return
        service = self.service

        def work():
            try:
                return asyncio.run(service.run(operation, **options))
            except SSHError as error:
                if error.code == FailureCode.CHECKSUM_MISMATCH:
                    raise ApiError("The download did not match the server copy. No file was saved.") from None
                if error.code == FailureCode.DOCKER_CONFIRMATION_REQUIRED:
                    raise ApiError("Allow sudo on the backup connection screen to access Docker.") from None
                raise ApiError(ERRORS[error.code]) from None
            except BackupError as error:
                raise ApiError(str(error)) from None
            except FileExistsError:
                raise ApiError("File already exists. Choose a different name.") from None
            except Exception:
                raise ApiError("Could not confirm the result. Check the server and refresh the list.") from None

        def done(items):
            if operation == BackupOperation.LIST:
                self.items = items
                self.show()
            elif operation == BackupOperation.DOWNLOAD:
                app.notice.set("Backup downloaded. Size and SHA-256 verified.")
            else:
                self.items = items + self.items
                self.show(items[0].id)
                if operation == BackupOperation.RESTORE:
                    app.notice.set("Database restored. The pre-restore backup is selected.")
                else:
                    app.notice.set("Backup created on the server.")

        app.request(work, done)
        app.notice.set({
            BackupOperation.LIST: "Checking the installation and loading backups…",
            BackupOperation.CREATE: "Backing up PostgreSQL…",
            BackupOperation.DOWNLOAD: "Downloading and verifying the backup…",
            BackupOperation.RESTORE: "Restoring the database and checking services. Keep the app open…",
        }[operation])
