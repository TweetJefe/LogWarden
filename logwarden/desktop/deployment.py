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
    app.screen("Обновление LogWarden", lambda: app.servers.show(profile.id))
    try:
        version = local_version()
        plan = DeploymentPlan(
            server=profile.server, version=version, install_dir=profile.install_dir,
            api_port=profile.api_port, update_existing=True,
        )
    except (OSError, ValueError, KeyError, TypeError):
        app.notice.set("Проверьте параметры профиля и версию проекта в pyproject.toml.")
        return
    target = profile.server
    ttk.Label(app.content, text=profile.name, style="Heading.TLabel").pack(anchor="w")
    ttk.Label(app.content, wraplength=620, text=(
        f"{target.username}@{target.host} · SSH {target.port} · API {plan.api_port}\n"
        f"Каталог · {plan.install_dir}\nВерсия локальных исходников · {version}"
    )).pack(anchor="w", pady=8)
    phrase = app.entry("Парольная фраза ключа SSH (если есть)")
    phrase.configure(show="•")

    def start():
        connector = AsyncSSHConnector(
            private_key=profile.private_key, passphrase=SecretStr(phrase.get()) if phrase.get() else None,
        )
        phrase.delete(0, "end")
        InstallationProgress(app, plan, SSHDeploymentEngine(connector), profile=profile)

    app.button("Проверить обновление", start, primary=True)
    app.notice.set("Сначала проверим установку и сравним версии. Для обновления потребуется подтверждение.")


def show_installation(app):
    if app.busy:
        return
    app.screen("Установка на сервер", app.connection)
    form = ttk.Frame(app.content)
    form.pack(fill="x")
    form.columnconfigure(1, weight=1)
    host = field(form, "Сервер", "")
    user = field(form, "Пользователь SSH", "")
    port = field(form, "Порт SSH", "22")
    key = field(form, "Приватный ключ", str(Path.home() / ".ssh" / "id_ed25519"))

    def choose_key():
        path = filedialog.askopenfilename(parent=app.root, title="Выберите приватный ключ SSH")
        if path:
            key.delete(0, "end")
            key.insert(0, path)

    ttk.Button(form, text="Обзор…", command=choose_key).grid(row=3, column=2, padx=(8, 0))
    phrase = field(form, "Парольная фраза ключа", "")
    phrase.configure(show="•")
    directory = field(form, "Каталог установки", "/opt/logwarden")
    api_port = field(form, "Порт API", "8000")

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
            app.notice.set("Проверьте адрес, пользователя, абсолютный путь и порты. Порты должны различаться.")
            return
        path = Path(key.get().strip())
        try:
            valid_key = path.is_file()
        except (OSError, ValueError):
            valid_key = False
        if not valid_key:
            app.notice.set("Выберите файл приватного ключа SSH.")
            return
        connector = AsyncSSHConnector(private_key=path, passphrase=SecretStr(phrase.get()) if phrase.get() else None)
        phrase.delete(0, "end")
        InstallationProgress(app, plan, SSHDeploymentEngine(connector), private_key=path.absolute())

    app.button("Проверить сервер", start, primary=True)
    app.notice.set("Ключ сервера должен быть в ~/.ssh/known_hosts. Установка начнётся только после подтверждения.")
    host.focus_set()


class InstallationProgress:
    def __init__(self, app, plan, engine, *, private_key=None, profile=None):
        self.app = app
        self.private_key = private_key
        self.profile = profile
        self.updating = plan.update_existing
        app.screen("Обновление LogWarden" if self.updating else "Установка LogWarden")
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
        app.button("Отменить", self.cancel, self.actions)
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
            self.counter.configure(text="Проверка завершена")
        else:
            self.counter.configure(text=f"Готово {count} из {len(STEPS)}")
        self.bar.configure(value=len(STEPS) if state.status == DeploymentStatus.UP_TO_DATE else count)
        status = state.status
        title, current, color = {
            DeploymentStatus.PENDING: ("Подготовка", "Ожидает", MUTED),
            DeploymentStatus.RUNNING: (STAGES.get(state.step), "В работе", INK),
            DeploymentStatus.AWAITING_CONFIRMATION: ("Результаты проверки", "Подтвердите", WAIT),
            DeploymentStatus.AWAITING_ADMIN: ("Первый администратор", "Нужны данные", WAIT),
            DeploymentStatus.CANCELLED: ("Установка отменена", "Отменено", MUTED),
            DeploymentStatus.FAILED: ("Ошибка установки", "Ошибка", RED),
            DeploymentStatus.UP_TO_DATE: ("Версия актуальна", "Готово", TEAL),
            DeploymentStatus.SUCCEEDED: ("Установка завершена", "Готово", TEAL),
        }[status]
        if self.updating:
            title = {
                DeploymentStatus.CANCELLED: "Обновление отменено",
                DeploymentStatus.FAILED: "Ошибка обновления",
                DeploymentStatus.SUCCEEDED: "Обновление завершено",
            }.get(status, title)
        if waiting:
            current, color = "Подтвердите", WAIT
        for index, row in enumerate(self.rows):
            if index < count:
                row.configure(text="Готово", foreground=TEAL)
            elif STEPS[index] == state.step:
                row.configure(text=current, foreground=color)
            else:
                row.configure(text="—", foreground=MUTED)
        self.detail(title, describe(state), color)

    def prompt(self, event):
        request = event.request
        if isinstance(request, DockerRequest):
            self.render(self.state, waiting=True)
            self.detail("Разрешение для Docker", docker_text(request), WAIT)
            label = "Разрешить"
        elif request.status == DeploymentStatus.AWAITING_ADMIN:
            self.render(request)
            self.admin_form(event)
            return
        else:
            self.render(request)
            label = "Обновить" if self.updating else "Установить"
        self.accept = self.app.button(label, lambda: self.reply(event, True), self.actions, primary=True)

    def admin_form(self, event):
        for widget in self.panel.winfo_children():
            widget.destroy()
        ttk.Label(self.panel, text="Первый администратор", style="Heading.TLabel").pack(anchor="w")
        form = ttk.Frame(self.panel)
        form.pack(fill="x", pady=8)
        form.columnconfigure(1, weight=1)
        name = field(form, "Имя", "")
        password = field(form, "Пароль", "")
        repeat = field(form, "Повторите", "")
        for entry in (password, repeat):
            entry.configure(show="•")
        name.focus_set()
        self.app.notice.set("Имя от 3 до 64 символов (a–z, цифры и _). Пароль от 15 до 128 символов.")

        def submit():
            if password.get() != repeat.get():
                self.app.notice.set("Пароли не совпадают.")
                return
            try:
                data = UserCreate(username=name.get().strip(), password=password.get())
            except ValidationError:
                self.app.notice.set("Проверьте имя (3–64 символа a–z, цифры и _) и длину пароля (15–128).")
                return
            password.delete(0, "end")
            repeat.delete(0, "end")
            self.reply(event, data)

        self.accept = self.app.button("Создать администратора", submit, self.actions, primary=True)

    def reply(self, event, value):
        self.accept.destroy()
        self.app.notice.set("")
        if self.state.status == DeploymentStatus.AWAITING_ADMIN:
            self.render(self.state.resume_bootstrap())
        elif self.state.status == DeploymentStatus.AWAITING_CONFIRMATION:
            self.detail("Подтверждено", "Переходим к подготовке Docker.")
        else:
            self.render(self.state)
        if not event.reply.done():
            event.reply.set_result(value)

    def cancel(self):
        self.job.cancel()
        for button in self.actions.winfo_children():
            button.configure(state="disabled")
        self.detail("Останавливаем операцию", CANCEL_NOTE)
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
                self.rows[STEPS.index(self.state.step)].configure(text="Ошибка", foreground=RED)
            self.detail("Ошибка", "Не удалось завершить операцию. Проверьте состояние сервера.", RED)
        else:
            if result is not None:
                self.render(result)
            elif self.state.status in {
                DeploymentStatus.PENDING, DeploymentStatus.RUNNING,
                DeploymentStatus.AWAITING_ADMIN, DeploymentStatus.AWAITING_CONFIRMATION,
            }:
                self.render(self.state.cancel())
        if self.profile:
            self.app.button("Мои серверы", lambda: self.app.servers.show(self.profile.id), self.actions)
            if self.state.status in (DeploymentStatus.SUCCEEDED, DeploymentStatus.UP_TO_DATE):
                self.app.button("Подключиться", lambda: self.app.servers.login(self.profile), self.actions, primary=True)
            return
        self.app.button("Ко входу", self.app.connection, self.actions)
        if self.state.status == DeploymentStatus.SUCCEEDED and self.private_key is not None:
            self.app.button(
                "Сохранить сервер",
                lambda: self.app.servers.edit(plan=self.state.plan, private_key=self.private_key),
                self.actions, primary=True,
            )
        elif self.state.status != DeploymentStatus.SUCCEEDED:
            self.app.button("Настройки установки", lambda: show_installation(self.app), self.actions)
