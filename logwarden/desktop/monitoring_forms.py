from functools import partial
from tkinter import ttk

from pydantic import ValidationError

from logwarden.auth.permissions import Permission
from logwarden.desktop.management import confirm
from logwarden.desktop.widgets import field, flag
from logwarden.detection.schemas import RuleCreate, RuleUpdate
from logwarden.logs.enums import LogLevel
from logwarden.services.enums import Environment
from logwarden.services.schemas import ServiceCreate, ServiceUpdate

HINTS = {
    "name": "Use a name between 1 and 100 characters.",
    "description": "Shorten the description to 2,000 characters or fewer.",
    "log_path": "Enter a relative path using / without .., such as payments/app.jsonl.",
    "auto_openrouter_model": "Enter a model in vendor/model format or leave the field blank.",
    "threshold": "Enter a threshold from 1 to 10,000.",
    "window_seconds": "Enter a window from 1 to 86,400 seconds.",
    "dedup_window_seconds": "Enter a grouping interval from 0 to 86,400 seconds.",
    "status_code": "Enter an HTTP status code from 400 to 599 or leave the field blank.",
}


def new_form(ui, title, back):
    ui.screen(title, back, section="Services")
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
    form = new_form(ui, "Service settings" if service else "New service", back)
    name = field(form, "Service name", service.name if service else "")
    env = field(form, "Environment", service.environment.value if service else "production",
                [item.value for item in Environment])
    path = field(form, "File in log directory", service.log_path if service else "")
    description = field(form, "Description", service.description if service else "")
    monitoring = flag(form, "Read new log entries", service.is_monitoring_enabled if service else False)
    auto = flag(form, "Start an investigation for each new incident", service.auto_investigation if service else False)
    model = field(form, "OpenRouter model", (service.auto_openrouter_model or "") if service else "")
    if service and service.auto_model_profile_id:
        note(ui, "This service uses a saved profile. Leave the model blank to keep it or use the desktop profile selector to change it.")
    note(ui, "Enter a path relative to LOG_SOURCE_ROOT on the server, such as payments/app.jsonl. "
             "For OpenRouter, enter vendor/model.")

    def save():
        try:
            data = ServiceCreate(
                name=name.get(), environment=env.get(), log_path=path.get(), description=description.get(),
                is_monitoring_enabled=monitoring.get(), auto_investigation=auto.get(),
                auto_openrouter_model=model.get().strip() or None,
                auto_model_profile_id=service.auto_model_profile_id if service and not model.get().strip() else None,
            )
        except ValidationError as exc:
            key = exc.errors()[0]["loc"][0]
            ui.notice.set("Use up to 100 characters. Start with a letter (a–z) or digit. Periods, hyphens, and underscores are allowed."
                          if key == "name" else HINTS.get(key, "Check the service settings."))
            return
        patch = changes(data, service) if service else {}
        if service:
            if not patch:
                ui.notice.set("No settings have changed.")
                return
            work = partial(ui.api.update_service, service.id, ServiceUpdate(**patch))
        else:
            work = partial(ui.api.create_service, data)
        warnings = []
        if service and {"name", "environment", "log_path", "is_monitoring_enabled"} & patch.keys():
            warnings.append("The read position will reset. Monitoring will start at the end of the file when enabled.")
        if data.is_monitoring_enabled and data.auto_investigation and data.auto_model_profile_id:
            warnings.append("The saved profile may send evidence to an external provider and incur charges.")
        if data.is_monitoring_enabled and data.auto_investigation and data.auto_openrouter_model:
            warnings.append(f"Log excerpts will be sent to OpenRouter ({data.auto_openrouter_model}). "
                            "If Git analysis is enabled on the server, a separate request will include the incident summary, "
                            "commit hashes, timestamps, and titles. API analysis sends HTTP methods, routes, "
                            "and error statistics. Requests may incur charges.")
        if warnings and not confirm(ui, "Save settings?", " ".join(warnings)):
            return
        ui.request(work, saved)

    ui.button("Save service", save, primary=True)


def rule_form(ui, service, back, saved, rule=None):
    if not ui.api.allows(Permission.SERVICE_MANAGE):
        return
    form = new_form(ui, "Rule settings" if rule else "New rule", back)
    name = field(form, "Name", rule.name if rule else "")
    level = field(form, "Log level", rule.level.value if rule and rule.level else "Any",
                  ["Any", *(item.value for item in LogLevel)])
    code = field(form, "HTTP status", rule.status_code if rule and rule.status_code else "")
    threshold = field(form, "Match threshold", rule.threshold if rule else 1)
    window = field(form, "Window (s)", rule.window_seconds if rule else 60)
    dedup = field(form, "Grouping (s)", rule.dedup_window_seconds if rule else 300)
    active = flag(form, "Enable rule", rule.is_enabled if rule else True)
    note(ui, "Specify a log level or HTTP status code. If you set both, both must match. "
             "Set grouping to 0 to create a separate incident for each trigger.")

    def number(widget):
        raw = widget.get().strip()
        return int(raw) if raw.isdecimal() and len(raw) <= 10 else None

    def save():
        if code.get().strip() and number(code) is None:
            ui.notice.set(HINTS["status_code"])
            return
        try:
            data = RuleCreate(
                name=name.get(), level=None if level.get() == "Any" else level.get(), status_code=number(code),
                threshold=number(threshold), window_seconds=number(window), dedup_window_seconds=number(dedup),
                is_enabled=active.get(),
            )
        except ValidationError as exc:
            loc = exc.errors()[0]["loc"]
            ui.notice.set(HINTS.get(loc[0], "Check the rule settings.") if loc else "Specify a log level or HTTP status code.")
            return
        if rule:
            patch = changes(data, rule)
            if not patch:
                ui.notice.set("No changes to this rule.")
                return
            work = partial(ui.api.update_rule, service.id, rule.id, RuleUpdate(**patch))
        else:
            work = partial(ui.api.create_rule, service.id, data)
        ui.request(work, saved)

    ui.button("Save rule", save, primary=True)
