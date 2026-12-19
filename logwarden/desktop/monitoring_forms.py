import tkinter as tk
from functools import partial
from tkinter import ttk

from pydantic import ValidationError

from logwarden.auth.permissions import Permission
from logwarden.desktop.management import confirm
from logwarden.detection.schemas import RuleCreate, RuleUpdate
from logwarden.logs.enums import LogLevel
from logwarden.services.enums import Environment
from logwarden.services.schemas import ServiceCreate, ServiceUpdate

HINTS = {
    "name": "Проверьте название. Допустимо от 1 до 100 символов.",
    "description": "Сократите описание до 2000 символов.",
    "log_path": "Укажите относительный путь к файлу через / без .., например payments/app.jsonl.",
    "auto_openrouter_model": "Введите модель в формате vendor/model или оставьте поле пустым.",
    "threshold": "Укажите порог от 1 до 10 000.",
    "window_seconds": "Укажите окно от 1 до 86 400 секунд.",
    "dedup_window_seconds": "Укажите интервал группировки от 0 до 86 400 секунд.",
    "status_code": "Введите HTTP-код от 400 до 599 или оставьте поле пустым.",
}


def field(form, label, value, choices=None):
    row = form.grid_size()[1]
    ttk.Label(form, text=label).grid(row=row, column=0, sticky="w", padx=(0, 14), pady=2)
    if choices:
        widget = ttk.Combobox(form, values=choices, state="readonly")
        widget.set(value)
    else:
        widget = ttk.Entry(form)
        widget.insert(0, value)
    widget.grid(row=row, column=1, sticky="ew", pady=2)
    return widget


def flag(form, label, value):
    checked = tk.BooleanVar(master=form, value=value)
    ttk.Checkbutton(form, text=label, variable=checked).grid(
        row=form.grid_size()[1], column=1, sticky="w", pady=3,
    )
    return checked


def new_form(ui, title, back):
    ui.screen(title, back, section="Сервисы")
    form = ttk.Frame(ui.content)
    form.pack(fill="x")
    form.columnconfigure(1, weight=1)
    return form


def note(ui, text):
    ttk.Label(ui.content, text=text, style="Muted.TLabel", wraplength=635).pack(anchor="w", pady=3)


def changes(data, current):
    return {key: value for key, value in data.model_dump().items() if value != getattr(current, key)}


def service_form(ui, back, saved, service=None):
    if not ui.api.allows(Permission.SERVICE_MANAGE):
        return
    form = new_form(ui, "Настройки сервиса" if service else "Новый сервис", back)
    name = field(form, "Имя сервиса", service.name if service else "")
    env = field(form, "Окружение", service.environment.value if service else "production",
                [item.value for item in Environment])
    path = field(form, "Файл в каталоге логов", service.log_path if service else "")
    description = field(form, "Описание", service.description if service else "")
    monitoring = flag(form, "Читать новые строки лога", service.is_monitoring_enabled if service else False)
    auto = flag(form, "Запускать расследование при новом инциденте", service.auto_investigation if service else False)
    model = field(form, "Модель OpenRouter", (service.auto_openrouter_model or "") if service else "")
    note(ui, "Путь задаётся относительно LOG_SOURCE_ROOT на сервере, например payments/app.jsonl. "
             "Пустая модель означает локальный анализ. Для OpenRouter укажите vendor/model.")

    def save():
        try:
            data = ServiceCreate(
                name=name.get(), environment=env.get(), log_path=path.get(), description=description.get(),
                is_monitoring_enabled=monitoring.get(), auto_investigation=auto.get(),
                auto_openrouter_model=model.get().strip() or None,
            )
        except ValidationError as exc:
            key = exc.errors()[0]["loc"][0]
            ui.notice.set("Имя до 100 символов. Начните с a–z или цифры. Допустимы точка, дефис и _."
                          if key == "name" else HINTS.get(key, "Проверьте настройки сервиса."))
            return
        patch = changes(data, service) if service else {}
        if service:
            if not patch:
                ui.notice.set("Настройки не изменились.")
                return
            work = partial(ui.api.update_service, service.id, ServiceUpdate(**patch))
        else:
            work = partial(ui.api.create_service, data)
        warnings = []
        if service and {"name", "environment", "log_path", "is_monitoring_enabled"} & patch.keys():
            warnings.append("Позиция чтения будет сброшена. При включении мониторинг начнётся с конца файла.")
        if data.is_monitoring_enabled and data.auto_investigation and data.auto_openrouter_model:
            warnings.append(f"Фрагменты логов будут отправляться в OpenRouter ({data.auto_openrouter_model}). "
                            "Если на сервере включён анализ Git, отдельным запросом передаются резюме сбоя, "
                            "SHA, время и заголовки коммитов. При анализе API передаются методы, маршруты "
                            "и статистика HTTP-ошибок. Запросы могут быть платными.")
        if warnings and not confirm(ui, "Сохранить настройки?", " ".join(warnings)):
            return
        ui.request(work, saved)

    ui.button("Сохранить сервис", save, primary=True)


def rule_form(ui, service, back, saved, rule=None):
    if not ui.api.allows(Permission.SERVICE_MANAGE):
        return
    form = new_form(ui, "Настройки правила" if rule else "Новое правило", back)
    name = field(form, "Название", rule.name if rule else "")
    level = field(form, "Уровень лога", rule.level.value if rule and rule.level else "Любой",
                  ["Любой", *(item.value for item in LogLevel)])
    code = field(form, "HTTP-код", rule.status_code if rule and rule.status_code else "")
    threshold = field(form, "Порог совпадений", rule.threshold if rule else 1)
    window = field(form, "Окно подсчёта, с", rule.window_seconds if rule else 60)
    dedup = field(form, "Группировка, с", rule.dedup_window_seconds if rule else 300)
    active = flag(form, "Правило включено", rule.is_enabled if rule else True)
    note(ui, "Укажите уровень или HTTP-код. Если заданы оба условия, должны совпасть оба. "
             "При группировке 0 каждое срабатывание создаёт отдельный инцидент.")

    def number(widget):
        raw = widget.get().strip()
        return int(raw) if raw.isdecimal() and len(raw) <= 10 else None

    def save():
        if code.get().strip() and number(code) is None:
            ui.notice.set(HINTS["status_code"])
            return
        try:
            data = RuleCreate(
                name=name.get(), level=None if level.get() == "Любой" else level.get(), status_code=number(code),
                threshold=number(threshold), window_seconds=number(window), dedup_window_seconds=number(dedup),
                is_enabled=active.get(),
            )
        except ValidationError as exc:
            loc = exc.errors()[0]["loc"]
            ui.notice.set(HINTS.get(loc[0], "Проверьте правило.") if loc else "Укажите уровень лога или HTTP-код.")
            return
        if rule:
            patch = changes(data, rule)
            if not patch:
                ui.notice.set("Правило не изменилось.")
                return
            work = partial(ui.api.update_rule, service.id, rule.id, RuleUpdate(**patch))
        else:
            work = partial(ui.api.create_rule, service.id, data)
        ui.request(work, saved)

    ui.button("Сохранить правило", save, primary=True)
