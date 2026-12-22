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
        app.screen("Мои серверы", app.connection)
        actions = ttk.Frame(app.content)
        actions.pack(side="bottom", fill="x", pady=(12, 0))
        try:
            profiles = self.store.entries()
        except ProfileError as exc:
            app.notice.set(str(exc))
            app.button("Обновить", self.show, actions)
            return
        if not profiles:
            ttk.Label(app.content, text="Добавьте SSH-подключение к установленному LogWarden.").pack(anchor="w")
            app.button("Добавить сервер", self.edit, actions, primary=True)
            return
        frame = ttk.Frame(app.content)
        frame.pack(fill="both", expand=True)
        tree = ttk.Treeview(frame, columns=("name", "target", "ssh", "api"), show="headings", selectmode="browse")
        for key, title, size in (
            ("name", "Название", 190), ("target", "Пользователь и сервер", 270),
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
        app.button("Подключиться", lambda: choose(self.login), actions, primary=True)
        app.button("Добавить", self.edit, actions)
        app.button("Изменить", lambda: choose(self.edit), actions)
        app.button("Обновить", lambda: choose(self.update), actions)
        app.button("Копии", lambda: choose(self.backups), actions)
        app.button("Удалить", lambda: choose(self.remove), actions)
        for button in actions.winfo_children():
            button.configure(width=0)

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
        app.screen("Настройки сервера" if profile else "Добавить сервер", self.show)
        form = ttk.Frame(app.content)
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)
        name = field(form, "Название", profile.name if profile else (target.host[:80] if target else ""))
        host = field(form, "Сервер", target.host if target else "")
        username = field(form, "Пользователь SSH", target.username if target else "")
        port = field(form, "Порт SSH", str(target.port) if target else "22")
        path = profile.private_key if profile else private_key or Path.home() / ".ssh" / "id_ed25519"
        key = field(form, "Приватный ключ", str(path))

        def choose_key():
            value = filedialog.askopenfilename(parent=app.root, title="Выберите приватный ключ SSH")
            if value:
                key.delete(0, "end")
                key.insert(0, value)

        ttk.Button(form, text="Обзор…", command=choose_key).grid(row=4, column=2, padx=(8, 0))
        directory = field(form, "Каталог установки", source.install_dir if source else "/opt/logwarden")
        api = field(form, "Порт API", str(source.api_port) if source else "8000")

        def save():
            try:
                target = ServerTarget(host=host.get().strip(), username=username.get().strip(), port=int(port.get()))
                item = ServerProfile(
                    name=name.get(), server=target, api_port=int(api.get()), install_dir=directory.get(),
                    private_key=Path(key.get().strip()).expanduser(), **({"id": profile.id} if profile else {}),
                )
                self.store.save(item, previous=profile)
            except (ValueError, RuntimeError):
                app.notice.set("Проверьте название, адрес, имя пользователя, абсолютные пути и номера портов.")
                return
            except ProfileError as exc:
                app.notice.set(str(exc))
                return
            self.show(item.id)

        app.button("Сохранить", save, primary=True)
        app.notice.set("На этом компьютере сохранятся настройки и путь к ключу. Пароли вводятся при подключении.")
        name.focus_set()

    def remove(self, profile):
        app = self.app
        app.screen("Удалить подключение?", self.show)
        ttk.Label(app.content, text=f"{profile.name} · {profile.server.host}", wraplength=620).pack(anchor="w")
        ttk.Label(app.content, text="Удалится только локальный профиль. Установка и данные на сервере сохранятся.").pack(
            anchor="w", pady=8,
        )

        def confirm():
            try:
                self.store.remove(profile)
            except ProfileError as exc:
                app.notice.set(str(exc))
                return
            self.show()

        app.button("Удалить профиль", confirm).configure(style="Danger.TButton")

    def login(self, profile, message=""):
        app = self.app
        self.disconnect()
        app.screen("Вход через SSH", lambda: self.show(profile.id))
        target = profile.server
        ttk.Label(app.content, wraplength=620, text=(
            f"{profile.name} · {target.username}@{target.host} · SSH {target.port} · API {profile.api_port}"
        )).pack(anchor="w")
        phrase = app.entry("Парольная фраза ключа SSH (если есть)")
        phrase.configure(show="•")
        username = app.entry("Имя пользователя LogWarden")
        password = app.entry("Пароль LogWarden")
        password.configure(show="•")
        actions = ttk.Frame(app.content)
        actions.pack(anchor="w", pady=(12, 0))

        def start(check=False):
            if app.busy:
                return
            try:
                credentials = None if check else LoginRequest(username=username.get().strip(), password=password.get())
            except ValidationError:
                app.notice.set("Введите имя пользователя и пароль LogWarden.")
                return
            connector = AsyncSSHConnector(
                private_key=profile.private_key, passphrase=SecretStr(phrase.get()) if phrase.get() else None,
            )
            phrase.delete(0, "end")
            password.delete(0, "end")
            self.connect(ServerConnection(profile, connector, credentials))

        app.button("Войти", start, actions, primary=True)
        app.button("Проверить подключение", lambda: start(True), actions)
        password.bind("<Return>", lambda event: start())
        username.focus_set()
        app.notice.set(message or "Ключ сервера проверяется по ~/.ssh/known_hosts.")

    def connect(self, connection):
        app = self.app
        self.disconnect()
        self.current = connection
        app.busy = True
        app.notice.set("Подключаемся по SSH и проверяем API…")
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
                    message = "Ошибка подключения. Проверьте параметры сервера и ключ SSH."
                else:
                    message = "Проверка пройдена. API и база данных доступны через SSH."
                if app.api is not None:
                    app.connection()
                    message = "SSH-соединение прервано. Войдите заново."
                self.login(profile, message)
                return
            if connection.ready.done() and app.api is None:
                app.root.title(f"LogWarden · {profile.name}")
                app.connected(connection.ready.result())
            self.timer = app.root.after(200 if app.api is not None else 60, poll)

        poll()
