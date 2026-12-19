from functools import partial
from tkinter import ttk

from pydantic import ValidationError

from logwarden.auth.permissions import Permission
from logwarden.desktop.api import PAGE_SIZE
from logwarden.desktop.management import confirm
from logwarden.desktop.monitoring_forms import note, rule_form, service_form
from logwarden.desktop.widgets import table, text_panel
from logwarden.services.enums import Environment
from logwarden.services.schemas import ServiceFilters

STATES = {"Весь мониторинг": None, "Включён": True, "Выключен": False}
ENVIRONMENTS = ["Все окружения", *(item.value for item in Environment)]


def bar(parent):
    frame = ttk.Frame(parent)
    frame.pack(fill="x", pady=(0, 5))
    return frame


def event_time(value):
    return value.astimezone().strftime("%d.%m.%Y %H:%M:%S")


def caption(name):
    return name if len(name) <= 34 else name[:33] + "…"


def condition(rule):
    parts = []
    if rule.level:
        parts.append(rule.level.value)
    if rule.status_code:
        parts.append(f"HTTP {rule.status_code}")
    return " + ".join(parts)


def analysis(service):
    if not service.auto_investigation:
        return "Выключено"
    return service.auto_openrouter_model or "Локально"


class Monitoring:
    def __init__(self, desktop):
        self.ui = desktop

    @property
    def can_manage(self):
        return self.ui.api.allows(Permission.SERVICE_MANAGE)

    def services(self, offset=0, search="", environment=ENVIRONMENTS[0], state="Весь мониторинг"):
        ui = self.ui
        if not ui.api.allows(Permission.SERVICE_READ):
            return ui.incidents()
        ui.screen("Сервисы", section="Сервисы")
        navigate = partial(self.services, search=search, environment=environment, state=state)
        back = partial(navigate, offset)
        actions = bar(ui.content)
        if self.can_manage:
            ui.button("Новый сервис", lambda: service_form(ui, back, lambda item: self.service(item.id, back)),
                      actions, primary=True)
        ui.button("Обновить", partial(ui.refresh_view, back), actions)
        filters = bar(ui.content)
        ttk.Label(filters, text="Имя").pack(side="left", padx=(0, 6))
        name = ttk.Entry(filters, width=14)
        name.insert(0, search)
        name.pack(side="left", fill="x", expand=True, padx=(0, 6))
        env = ttk.Combobox(filters, state="readonly", values=ENVIRONMENTS, width=16)
        env.set(environment)
        env.pack(side="left", padx=(0, 6))
        status = ttk.Combobox(filters, state="readonly", values=list(STATES), width=18)
        status.set(state)
        status.pack(side="left", padx=(0, 6))

        def apply(event=None):
            if not ui.busy:
                self.services(0, name.get().strip(), env.get(), status.get())

        ui.button("Найти", apply, filters)
        name.bind("<Return>", apply)
        try:
            query = ServiceFilters(
                search=search or None, environment=None if environment == ENVIRONMENTS[0] else environment,
                is_monitoring_enabled=STATES[state], offset=offset, limit=PAGE_SIZE + 1,
            )
        except ValidationError:
            ui.notice.set("Для поиска введите до 100 символов. Допустимы латинские буквы, цифры, точка, дефис и _.")
            return

        def loaded(items):
            if not items:
                note(ui, "Сервисов на этой странице нет.")
            rows = [
                (s.name, s.environment.value, "Включён" if s.is_monitoring_enabled else "Выключен", analysis(s))
                for s in items[:PAGE_SIZE]
            ]
            columns = [("Сервис", 175), ("Окружение", 130), ("Мониторинг", 135), ("Авторасследование", 195)]
            action = table(ui.content, columns, rows, lambda n: self.service(items[n].id, back))
            ui.pager(items, offset, navigate, action)

        ui.request(partial(ui.api.services, query), loaded)

    def service(self, service_id, back, offset=0):
        ui = self.ui
        api = ui.api
        navigate = partial(self.service, service_id, back)
        reload = partial(navigate, offset)
        ui.screen("Мониторинг сервиса", back, section="Сервисы")
        actions = bar(ui.content)
        ui.button("Обновить", partial(ui.refresh_view, reload), actions)

        def fetch():
            return api.service(service_id), api.monitoring_status(service_id), api.rules(service_id, offset)

        def loaded(result):
            service, status, rules = result
            if not rules and offset:
                navigate(max(0, offset - PAGE_SIZE))
                return

            def remove():
                if confirm(ui, "Удалить сервис?", f"{service.name} ({service.environment.value}) и его правила "
                           "будут удалены. Файл логов останется на сервере."):
                    ui.request(partial(api.delete_service, service_id), lambda _: back())

            def edit():
                service_form(ui, reload, lambda _: reload(), service)

            if self.can_manage:
                ui.button("Настройки", edit, actions)
                ui.button("Удалить сервис", remove, actions)
            ui.button("Срабатывания", partial(self.groups, service, reload), actions)
            enabled = "Включён" if status.is_monitoring_enabled else "Выключен"
            checked = event_time(status.last_checked_at) if status.last_checked_at else "ещё не было"
            details = [
                f"{service.name}   ·   {service.environment.value}   ·   Мониторинг   {enabled}",
                f"Файл   {service.log_path}     ·     Авторасследование   {analysis(service)}",
                f"Последняя проверка   {checked}     ·     Позиция   {status.byte_offset} Б",
                f"Прочитано записей   {status.entries_read}     ·     Некорректных строк   {status.invalid_lines}",
            ]
            if not service.auto_investigation and service.auto_openrouter_model:
                details.append(f"Модель OpenRouter   {service.auto_openrouter_model}")
            if service.description:
                details.append(service.description)
            info = text_panel(ui.content, ui.family)
            info.master.pack_configure(pady=(0, 6))
            info.configure(height=2, pady=4)
            if status.last_error:
                info.tag_configure("error", foreground="#a72e28")
                info.insert("end", f"Ошибка чтения · {status.last_error}\n", "error")
            info.insert("end", "\n".join(details))
            info.configure(state="disabled")
            header = bar(ui.content)
            ttk.Label(header, text="Правила", style="Heading.TLabel").pack(side="left", padx=(0, 16))
            if self.can_manage:
                ui.button("Новое правило", lambda: rule_form(ui, service, reload, lambda _: navigate(0)),
                          header, primary=True)
            if not rules:
                note(ui, "Для этого сервиса ещё нет правил.")
                return
            rows = [
                (r.name, condition(r), r.threshold, r.window_seconds, r.dedup_window_seconds,
                 "Да" if r.is_enabled else "Нет") for r in rules[:PAGE_SIZE]
            ]
            columns = [("Правило", 160), ("Условия", 165), ("Порог", 65), ("Окно, с", 75),
                       ("Группировка, с", 124), ("Вкл.", 60)]
            action = table(ui.content, columns, rows, lambda n: self.rule(service, rules[n].id, reload), height=1)
            ui.pager(rules, offset, navigate, action)

        ui.request(fetch, loaded)

    def rule(self, service, rule_id, back):
        ui = self.ui
        ui.screen("Правило обнаружения", back, section="Сервисы")
        reload = partial(self.rule, service, rule_id, back)

        def loaded(rule):
            def remove():
                if confirm(ui, "Удалить правило?", f"Удалить «{rule.name}» для {service.name} "
                           f"({service.environment.value})? История срабатываний сохранится."):
                    ui.request(partial(ui.api.delete_rule, service.id, rule.id), lambda _: back())

            actions = bar(ui.content)
            if self.can_manage:
                ui.button("Изменить правило", lambda: rule_form(ui, service, reload, lambda _: reload(), rule),
                          actions, primary=True)
                ui.button("Удалить правило", remove, actions)
            ui.button("Срабатывания правила", partial(self.groups, service, reload, rule), actions)
            note(ui, f"{service.name}   ·   {service.environment.value}")
            ttk.Label(ui.content, text=rule.name, style="Heading.TLabel", wraplength=630).pack(anchor="w")
            note(ui, "Включено" if rule.is_enabled else "Выключено")
            note(ui, f"{condition(rule)}   ·   Порог {rule.threshold} за {rule.window_seconds} с")
            note(ui, f"Группировка повторов   {rule.dedup_window_seconds} с")

        ui.request(partial(ui.api.rule, service.id, rule_id), loaded)

    def groups(self, service, back, rule=None, offset=0):
        ui = self.ui
        navigate = partial(self.groups, service, back, rule)
        reload = partial(navigate, offset)
        ui.screen("Группы срабатываний", back, section="Сервисы")
        scope = f"   ·   {rule.name}" if rule else ""
        note(ui, f"{service.name}   ·   {service.environment.value}{scope}")
        ui.button("Обновить", partial(ui.refresh_view, reload), bar(ui.content))

        def loaded(items):
            if not items:
                note(ui, "Срабатываний на этой странице нет.")
            rows = [
                (g.rule_name, condition(g), g.occurrence_count, event_time(g.first_seen_at), event_time(g.last_seen_at))
                for g in items[:PAGE_SIZE]
            ]
            columns = [("Правило", 140), ("Условия", 155), ("Всего", 65), ("Первое", 140), ("Последнее", 140)]
            action = table(ui.content, columns, rows, lambda n: self.group(service, items[n], reload))
            ui.pager(items, offset, navigate, action)

        ui.request(partial(ui.api.detection_groups, service.id, offset, rule.id if rule else None), loaded)

    def group(self, service, group, back, offset=0):
        ui = self.ui
        navigate = partial(self.group, service, group, back)
        reload = partial(navigate, offset)
        ui.screen(caption(group.rule_name), back, section="Сервисы")
        note(ui, f"{service.name}   ·   {service.environment.value}   ·   Срабатываний в группе   {group.occurrence_count}")
        if group.incident_id is not None:
            def open_incident():
                ui.request(partial(ui.api.incident, group.incident_id), lambda item: ui.incident(item, parent=reload))

            ui.button("Открыть инцидент", open_incident, bar(ui.content), primary=True)

        def loaded(items):
            rows = [
                (event_time(d.triggered_at), d.rule_name, condition(d), d.threshold, d.window_seconds,
                 d.dedup_window_seconds) for d in items[:PAGE_SIZE]
            ]
            columns = [("Событие", 145), ("Правило", 130), ("Условия", 145), ("Порог", 65),
                       ("Окно, с", 75), ("Группировка, с", 120)]
            table(ui.content, columns, rows, None)
            ui.pager(items, offset, navigate, None)

        ui.request(partial(ui.api.detections, service.id, group.group_id, offset), loaded)
