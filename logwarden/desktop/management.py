import re
from functools import partial
from tkinter import messagebox, ttk

from pydantic import ValidationError

from logwarden.auth.permissions import Permission
from logwarden.auth.schemas import PasswordChange
from logwarden.desktop.api import PAGE_SIZE
from logwarden.desktop.audit_view import show_audit
from logwarden.desktop.widgets import ROLES, local_time, role_name, table
from logwarden.users.enums import UserRole
from logwarden.users.schemas import UserCreate, UserUpdate

STATUSES = {"Все статусы": None, "Активные": True, "Заблокированные": False}
NAME_HINT = "Имя должно содержать от 3 до 64 символов. Используйте a–z, цифры и знак _."


def status_name(active):
    return "Активен" if active else "Заблокирован"


def confirm(ui, title, message):
    return not ui.busy and messagebox.askyesno(
        title, message, parent=ui.root, icon="warning", default="no",
    )


class Management:
    def __init__(self, desktop):
        self.ui = desktop

    def audit(self):
        show_audit(self.ui)

    def profile(self, message=""):
        ui = self.ui
        user = ui.api.profile
        ui.screen("Мой профиль", section="Мой профиль")
        self.identity(user)
        bar = self.actions()
        ui.button("Мои сессии", lambda: self.sessions(user, self.profile), bar, primary=True)
        ui.button("Сменить пароль", lambda: self.credentials(self.profile, user), bar)
        ui.notice.set(message)

    def identity(self, user):
        parent = self.ui.content
        ttk.Label(parent, text=user.username, style="Heading.TLabel", wraplength=630).pack(anchor="w")
        info = f"{role_name(user.role)}   ·   {status_name(user.is_active)}   ·   Вход {local_time(user.last_login_at)}"
        ttk.Label(parent, text=info, style="Muted.TLabel").pack(anchor="w", pady=5)
        row = ttk.Frame(parent)
        row.pack(fill="x")
        ttk.Label(row, text="ID пользователя", style="Muted.TLabel").pack(side="left", padx=(0, 8))
        field = ttk.Entry(row, width=43)
        field.insert(0, str(user.id))
        field.configure(state="readonly")
        field.pack(side="left")

    def actions(self):
        row = ttk.Frame(self.ui.content)
        row.pack(fill="x", pady=(12, 0))
        return row

    def team(self, offset=0, search="", role="Все роли", status="Все статусы"):
        ui = self.ui
        if not ui.api.allows(Permission.USER_READ):
            return ui.incidents()
        ui.screen("Команда", section="Команда")
        bar = ttk.Frame(ui.content)
        bar.pack(fill="x")
        if ui.api.allows(Permission.USER_CREATE):
            ui.button("Добавить участника", lambda: self.credentials(back), bar, primary=True)
        ui.button("Обновить", lambda: ui.refresh_view(back), bar)
        fields = self.actions()
        ttk.Label(fields, text="Имя").pack(side="left", padx=(0, 6))
        name = ttk.Entry(fields, width=14)
        name.insert(0, search)
        name.pack(side="left", fill="x", expand=True, padx=(0, 6))
        roles = ttk.Combobox(fields, values=["Все роли", *ROLES], width=17, state="readonly")
        roles.set(role)
        roles.pack(side="left", padx=(0, 6))
        states = ttk.Combobox(fields, values=list(STATUSES), width=18, state="readonly")
        states.set(status)
        states.pack(side="left", padx=(0, 6))

        def apply(event=None):
            if ui.busy:
                return
            value = name.get().strip()
            if not re.fullmatch(r"[a-zA-Z0-9_]{0,64}", value):
                ui.notice.set("Для поиска используйте латинские буквы, цифры и знак _.")
                return
            self.team(0, value, roles.get(), states.get())

        ui.button("Найти", apply, fields)
        name.bind("<Return>", apply)
        navigate = partial(self.team, search=search, role=role, status=status)
        back = partial(navigate, offset)

        def loaded(users):
            if not users:
                ttk.Label(ui.content, text="Участников по этим условиям нет.").pack(anchor="w", pady=12)
            rows = [
                (u.username, role_name(u.role), status_name(u.is_active), local_time(u.last_login_at))
                for u in users[:PAGE_SIZE]
            ]

            def open_member(index):
                ui.request(partial(ui.api.user, users[index].id), lambda user: self.member(user, back))

            selected = table(ui.content, [
                ("Участник", 210), ("Роль", 155), ("Статус", 145), ("Последний вход", 155),
            ], rows, open_member)
            ui.pager(users, offset, navigate, selected)

        ui.request(partial(ui.api.users, offset, search, ROLES.get(role), STATUSES[status]), loaded)

    def member(self, user, back, message=""):
        ui = self.ui
        if not ui.api.allows(Permission.USER_READ):
            return self.profile(message)
        ui.screen("Участник команды", back, section="Команда")
        own = user.id == ui.api.profile.id
        self.identity(user)
        reopen = partial(self.member, user, back)

        def saved(updated):
            if ui.api.profile is None:
                ui.connection("Ваша учётная запись заблокирована.")
                return
            ui.show_profile(ui.api.profile)
            self.member(updated, back, "Изменения сохранены.")

        def rename():
            try:
                data = UserUpdate(username=name.get().strip())
            except ValidationError:
                ui.notice.set(NAME_HINT)
                return
            if data.username != user.username:
                ui.request(partial(ui.api.rename_user, user.id, data), saved)

        def change_role():
            new = ROLES[role.get()]
            if new == user.role:
                return
            warning = " Вы потеряете доступ к управлению командой." if own else ""
            if confirm(ui, "Изменить роль", f"Назначить {user.username} роль «{role.get()}»?{warning}"):
                ui.request(partial(ui.api.change_role, user.id, new), saved)

        def change_status():
            note = " Все активные сессии завершатся." if user.is_active else " Потребуется новый вход."
            if confirm(ui, status_action, f"{status_action} {user.username}?{note}"):
                ui.request(partial(ui.api.change_status, user.id, not user.is_active), saved)

        if ui.api.allows(Permission.USER_UPDATE):
            bar = self.actions()
            name = ttk.Entry(bar, width=32)
            name.insert(0, user.username)
            name.pack(side="left", padx=(0, 8))
            ui.button("Переименовать", rename, bar)
        if ui.api.allows(Permission.USER_CHANGE_ROLE):
            bar = self.actions()
            role = ttk.Combobox(bar, values=list(ROLES), width=30, state="readonly")
            role.set(role_name(user.role))
            role.pack(side="left", padx=(0, 8))
            ui.button("Изменить роль", change_role, bar)

        bar = self.actions()
        if ui.api.allows(Permission.USER_SESSION_READ):
            ui.button("Сессии", lambda: self.sessions(user, reopen), bar)
        if ui.api.allows(Permission.AUDIT_READ):
            ui.button("История", lambda: show_audit(ui, target=str(user.id), back=reopen), bar)
        if own or ui.api.allows(Permission.USER_RESET_PASSWORD):
            ui.button("Сменить пароль" if own else "Сбросить пароль", lambda: self.credentials(reopen, user), bar)
        if ui.api.allows(Permission.USER_CHANGE_STATUS):
            status_action = "Заблокировать" if user.is_active else "Разблокировать"
            button = ui.button(status_action, change_status, bar)
            if user.is_active:
                button.configure(style="Danger.TButton")
        ui.notice.set(message)

    def credentials(self, back, user=None):
        ui = self.ui
        creating = user is None
        own = not creating and user.id == ui.api.profile.id
        action = "Создать участника" if creating else "Сменить пароль" if own else "Сбросить пароль"
        ui.screen(action, back, section="Мой профиль" if own else "Команда")
        if creating:
            hint = "Начальная роль — наблюдатель. После создания её можно изменить в карточке."
        else:
            hint = f"Все сессии пользователя {user.username} завершатся. Потребуется новый вход."
        ttk.Label(ui.content, text=hint, style="Muted.TLabel", wraplength=640).pack(anchor="w")
        first = ui.entry("Имя пользователя" if creating else "Ваш текущий пароль")
        if not creating:
            first.configure(show="•")
        password = ui.entry("Новый пароль · от 15 до 128 символов")
        repeat = ui.entry("Повторите новый пароль")
        for field in (password, repeat):
            field.configure(show="•")
        first.focus_set()

        def save(event=None):
            if ui.busy:
                return
            if password.get() != repeat.get():
                ui.notice.set("Пароли не совпадают.")
                repeat.focus_set()
                return
            if not 15 <= len(password.get()) <= 128:
                ui.notice.set("Новый пароль должен содержать от 15 до 128 символов.")
                return
            if creating:
                try:
                    data = UserCreate(username=first.get().strip(), password=password.get())
                except ValidationError:
                    ui.notice.set(NAME_HINT)
                    return
                work = partial(ui.api.create_user, data)
            else:
                try:
                    data = PasswordChange(current_password=first.get(), new_password=password.get())
                except ValidationError:
                    ui.notice.set("Введите свой текущий пароль и отличный от него новый пароль.")
                    return
                if not confirm(ui, action, f"{action} для {user.username} и завершить все сессии?"):
                    return
                work = partial(ui.api.change_password, data, None if own else user.id)
                first.delete(0, "end")
            password.delete(0, "end")
            repeat.delete(0, "end")
            ui.request(work, done)

        def done(created):
            if creating:
                self.member(created, back, "Участник создан.")
            elif own:
                ui.connection("Пароль изменён. Войдите с новым паролем.")
            else:
                back()
                ui.notice.set("Пароль сброшен. Сессии участника завершены.")

        repeat.bind("<Return>", save)
        ui.button(action, save, primary=True)

    def sessions(self, user, back, offset=0):
        ui = self.ui
        own = user.id == ui.api.profile.id
        if not own and not ui.api.allows(Permission.USER_SESSION_READ):
            return ui.incidents()
        user_id = None if own else user.id
        ui.screen("Мои сессии" if own else "Сессии участника", back, section="Мой профиль" if own else "Команда")
        navigate = partial(self.sessions, user, back)
        bar = ttk.Frame(ui.content)
        bar.pack(fill="x")
        ui.button("Обновить", lambda: ui.refresh_view(partial(navigate, offset)), bar)
        ttk.Label(bar, text=user.username, style="Muted.TLabel", width=28).pack(side="right")

        def finished(_):
            if ui.api.profile is None:
                ui.connection("Сессия завершена. Войдите снова.")
            else:
                navigate(0)

        def revoke_all():
            note = " Текущая сессия тоже завершится." if own else ""
            if confirm(ui, "Завершить все", f"Завершить все сессии {user.username}?{note}"):
                ui.request(partial(ui.api.revoke_all_sessions, user_id), finished)

        def loaded(items):
            if not items:
                ttk.Label(ui.content, text="На этой странице нет активных сессий.").pack(anchor="w", pady=12)
            can_revoke = own or ui.api.allows(Permission.USER_SESSION_REVOKE)
            if can_revoke and items:
                ui.button("Завершить все", revoke_all, bar).configure(style="Danger.TButton")

            def revoke(index):
                item = items[index]
                label = "текущую сессию" if item.is_current else f"сессию {str(item.id)[-8:]}"
                if confirm(ui, "Завершить сессию", f"Завершить {label} пользователя {user.username}?"):
                    ui.request(partial(ui.api.revoke_session, item, user_id), finished)

            rows = [
                ("Текущая" if s.is_current else str(s.id)[-8:], local_time(s.created_at),
                 local_time(s.refreshed_at), local_time(s.expires_at))
                for s in items[:PAGE_SIZE]
            ]
            selected = table(ui.content, [
                ("Сессия", 110), ("Вход", 165), ("Обновление", 165), ("Истекает", 165),
            ], rows, revoke if can_revoke else None)
            ui.pager(items, offset, navigate, selected if can_revoke else None, "Завершить выбранную")

        ui.request(partial(ui.api.sessions, offset, user_id), loaded)
