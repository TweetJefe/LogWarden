import asyncio
from datetime import UTC, datetime
from pathlib import Path
from tkinter import filedialog, ttk

from pydantic import SecretStr

from logwarden.deployment.backups import Backup, BackupError, BackupOperation, BackupService
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.schemas import DeploymentPlan
from logwarden.deployment.ssh import AsyncSSHConnector
from logwarden.deployment.state import FailureCode
from logwarden.desktop.api import ApiError
from logwarden.desktop.deployment_progress import ERRORS


def timestamp(backup: Backup) -> str:
    return datetime.fromtimestamp(backup.created_at, UTC).strftime("%Y-%m-%d %H:%M:%S")


class Backups:
    def __init__(self, app, profile):
        self.app = app
        self.profile = profile
        self.items = ()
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

    def open(self):
        app = self.app
        self.header("Резервные копии", self.leave)
        ttk.Label(app.content, wraplength=620, text=(
            "Копии PostgreSQL хранятся на сервере. Настройки .env сохраняются отдельно. "
            "Исходные файлы логов и Redis в копию не входят."
        )).pack(anchor="w")
        phrase = app.entry("Парольная фраза ключа SSH (если есть)")
        phrase.configure(show="•")
        sudo = ttk.Checkbutton(app.content, text="Разрешить sudo для Docker при необходимости")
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
                app.notice.set("Проверьте параметры SSH и порты в профиле.")
                return
            phrase.delete(0, "end")
            self.service = BackupService(connector, plan, allow_sudo=sudo.instate(["selected"]))
            self.run(BackupOperation.LIST)

        app.button("Загрузить список", connect, primary=True)
        phrase.bind("<Return>", lambda event: connect())
        phrase.focus_set()

    def show(self, selected=None):
        app = self.app
        self.header("Резервные копии", self.leave)
        actions = ttk.Frame(app.content)
        actions.pack(side="bottom", fill="x", pady=(12, 0))
        ttk.Label(app.content, text="Скачанный файл содержит данные команды. Храните его в защищённом месте.",
                  wraplength=620).pack(anchor="w", pady=(0, 8))
        frame = ttk.Frame(app.content)
        frame.pack(fill="both", expand=True)
        tree = ttk.Treeview(frame, columns=("time", "kind", "version", "size", "id"), show="headings", selectmode="browse")
        for key, title, width in (
            ("time", "Создана (UTC)", 166), ("kind", "Тип", 124), ("version", "Версия", 80),
            ("size", "Размер, КиБ", 100), ("id", "Номер", 90),
        ):
            tree.heading(key, text=title)
            tree.column(key, width=width, minwidth=50)
        scroll = ttk.Scrollbar(frame, command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        tree.pack(fill="both", expand=True)
        by_id = {item.id: item for item in self.items}
        for item in self.items:
            kind = "Ручная" if item.kind == "manual" else "Перед заменой"
            tree.insert("", "end", iid=item.id, values=(
                timestamp(item), kind, item.version, (item.size + 1023) // 1024, item.id[-8:],
            ))
        if by_id:
            key = selected if selected in by_id else self.items[0].id
            tree.selection_set(key)
            tree.see(key)
        else:
            app.notice.set("На сервере пока нет копий.")

        def choose(action):
            if app.busy:
                return
            if tree.selection():
                action(by_id[tree.selection()[0]])
            else:
                app.notice.set("Сначала выберите копию.")

        app.button("Создать копию", lambda: self.run(BackupOperation.CREATE), actions, primary=True)
        app.button("Обновить", lambda: self.run(BackupOperation.LIST), actions)
        app.button("Скачать", lambda: choose(self.download), actions)
        app.button("Восстановить", lambda: choose(self.confirm), actions)

    def download(self, item):
        path = filedialog.asksaveasfilename(
            parent=self.app.root, title="Сохранить копию PostgreSQL", defaultextension=".dump",
            initialfile=f"logwarden-{item.id}.dump", confirmoverwrite=False,
        )
        if path:
            self.run(BackupOperation.DOWNLOAD, backup=item, destination=Path(path))

    def confirm(self, item):
        app = self.app
        self.header("Заменить рабочую базу?", lambda: self.show(item.id))
        ttk.Label(app.content, wraplength=620, text=(
            f"Копия от {timestamp(item)} UTC · LogWarden {item.version} · схема {item.revision}\n\n"
            "Сервисы остановятся на время замены. Более поздние изменения останутся в страховочной копии. "
            "Сеансы завершатся, активные расследования и очередь будут отменены. "
            "Авторасследования отключатся. Войдите с паролем из копии и проверьте лимиты."
        )).pack(anchor="w")
        code = app.entry(f"Для подтверждения введите номер копии {item.id[-8:]}")

        def restore():
            confirmation = code.get()
            if confirmation != item.id[-8:]:
                app.notice.set("Номер копии не совпадает.")
                return
            code.delete(0, "end")
            self.run(BackupOperation.RESTORE, backup=item, confirmation=confirmation)

        app.button("Заменить базу", restore).configure(style="Danger.TButton")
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
                    raise ApiError("Полученный файл не совпадает с копией на сервере. Файл не сохранён.") from None
                if error.code == FailureCode.DOCKER_CONFIRMATION_REQUIRED:
                    raise ApiError("Для доступа к Docker разрешите sudo на экране подключения к копиям.") from None
                raise ApiError(ERRORS[error.code]) from None
            except BackupError as error:
                raise ApiError(str(error)) from None
            except FileExistsError:
                raise ApiError("Файл уже существует. Выберите другое имя.") from None
            except Exception:
                raise ApiError("Не удалось подтвердить результат. Проверьте сервер и обновите список.") from None

        def done(items):
            if operation == BackupOperation.LIST:
                self.items = items
                self.show()
            elif operation == BackupOperation.DOWNLOAD:
                app.notice.set("Копия скачана. Размер и SHA-256 проверены.")
            else:
                self.items = items + self.items
                self.show(items[0].id)
                if operation == BackupOperation.RESTORE:
                    app.notice.set("База восстановлена. Выбрана копия предыдущего состояния.")
                else:
                    app.notice.set("Копия создана на сервере.")

        app.request(work, done)
        app.notice.set({
            BackupOperation.LIST: "Проверяем установку и загружаем список…",
            BackupOperation.CREATE: "Создаём копию PostgreSQL…",
            BackupOperation.DOWNLOAD: "Скачиваем и проверяем копию…",
            BackupOperation.RESTORE: "Восстанавливаем базу и проверяем сервисы. Не закрывайте клиент…",
        }[operation])
