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

STATES = {"All monitoring states": None, "Enabled": True, "Disabled": False}
ENVIRONMENTS = ["All environments", *(item.value for item in Environment)]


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
        return "Off"
    if service.auto_model_profile_id:
        return f"Saved profile {service.auto_model_profile_id}"
    return service.auto_openrouter_model or "Local"


class Monitoring:
    def __init__(self, desktop):
        self.ui = desktop

    @property
    def can_manage(self):
        return self.ui.api.allows(Permission.SERVICE_MANAGE)

    def services(self, offset=0, search="", environment=ENVIRONMENTS[0], state="All monitoring states"):
        ui = self.ui
        if not ui.api.allows(Permission.SERVICE_READ):
            return ui.incidents()
        ui.screen("Services", section="Services")
        navigate = partial(self.services, search=search, environment=environment, state=state)
        back = partial(navigate, offset)
        actions = bar(ui.content)
        if self.can_manage:
            ui.button("New service", lambda: service_form(ui, back, lambda item: self.service(item.id, back)),
                      actions, primary=True)
        ui.button("Refresh", partial(ui.refresh_view, back), actions)
        filters = bar(ui.content)
        ttk.Label(filters, text="Name").pack(side="left", padx=(0, 6))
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

        ui.button("Search", apply, filters)
        name.bind("<Return>", apply)
        try:
            query = ServiceFilters(
                search=search or None, environment=None if environment == ENVIRONMENTS[0] else environment,
                is_monitoring_enabled=STATES[state], offset=offset, limit=PAGE_SIZE + 1,
            )
        except ValidationError:
            ui.notice.set("Search using up to 100 characters. Use letters A–Z, digits, periods, hyphens, and underscores.")
            return

        def loaded(items):
            if not items:
                note(ui, "No services on this page.")
            rows = [
                (s.name, s.environment.value, "Enabled" if s.is_monitoring_enabled else "Disabled", analysis(s))
                for s in items[:PAGE_SIZE]
            ]
            columns = [("Service", 175), ("Environment", 130), ("Monitoring", 135), ("Auto-investigation", 195)]
            action = table(ui.content, columns, rows, lambda n: self.service(items[n].id, back))
            ui.pager(items, offset, navigate, action)

        ui.request(partial(ui.api.services, query), loaded)

    def service(self, service_id, back, offset=0):
        ui = self.ui
        api = ui.api
        navigate = partial(self.service, service_id, back)
        reload = partial(navigate, offset)
        ui.screen("Service monitoring", back, section="Services")
        actions = bar(ui.content)
        ui.button("Refresh", partial(ui.refresh_view, reload), actions)

        def fetch():
            return api.service(service_id), api.monitoring_status(service_id), api.rules(service_id, offset)

        def loaded(result):
            service, status, rules = result
            if not rules and offset:
                navigate(max(0, offset - PAGE_SIZE))
                return

            def remove():
                if confirm(ui, "Delete service?", f"{service.name} ({service.environment.value}) and its rules "
                           "will be deleted. The log file will stay on the server."):
                    ui.request(partial(api.delete_service, service_id), lambda _: back())

            def edit():
                service_form(ui, reload, lambda _: reload(), service)

            if self.can_manage:
                ui.button("Settings", edit, actions)
                ui.button("Delete service", remove, actions)
            ui.button("Triggers", partial(self.groups, service, reload), actions)
            enabled = "Enabled" if status.is_monitoring_enabled else "Disabled"
            checked = event_time(status.last_checked_at) if status.last_checked_at else "never"
            details = [
                f"{service.name}   ·   {service.environment.value}   ·   Monitoring   {enabled}",
                f"File   {service.log_path}     ·     Auto-investigation   {analysis(service)}",
                f"Last check   {checked}     ·     Offset   {status.byte_offset} B",
                f"Entries read   {status.entries_read}     ·     Invalid lines   {status.invalid_lines}",
            ]
            if not service.auto_investigation and service.auto_openrouter_model:
                details.append(f"OpenRouter model   {service.auto_openrouter_model}")
            if service.description:
                details.append(service.description)
            info = text_panel(ui.content, ui.family)
            info.master.pack_configure(pady=(0, 6))
            info.configure(height=2, pady=4)
            if status.last_error:
                info.tag_configure("error", foreground="#a72e28")
                info.insert("end", f"Read error · {status.last_error}\n", "error")
            info.insert("end", "\n".join(details))
            info.configure(state="disabled")
            header = bar(ui.content)
            ttk.Label(header, text="Rules", style="Heading.TLabel").pack(side="left", padx=(0, 16))
            if self.can_manage:
                ui.button("New rule", lambda: rule_form(ui, service, reload, lambda _: navigate(0)),
                          header, primary=True)
            if not rules:
                note(ui, "No rules for this service yet.")
                return
            rows = [
                (r.name, condition(r), r.threshold, r.window_seconds, r.dedup_window_seconds,
                 "Yes" if r.is_enabled else "No") for r in rules[:PAGE_SIZE]
            ]
            columns = [("Rule", 160), ("Conditions", 165), ("Threshold", 65), ("Window (s)", 75),
                       ("Grouping (s)", 124), ("On", 60)]
            action = table(ui.content, columns, rows, lambda n: self.rule(service, rules[n].id, reload), height=1)
            ui.pager(rules, offset, navigate, action)

        ui.request(fetch, loaded)

    def rule(self, service, rule_id, back):
        ui = self.ui
        ui.screen("Detection rule", back, section="Services")
        reload = partial(self.rule, service, rule_id, back)

        def loaded(rule):
            def remove():
                if confirm(ui, "Delete rule?", f"Delete “{rule.name}” for {service.name} "
                           f"({service.environment.value})? Trigger history will be preserved."):
                    ui.request(partial(ui.api.delete_rule, service.id, rule.id), lambda _: back())

            actions = bar(ui.content)
            if self.can_manage:
                ui.button("Edit rule", lambda: rule_form(ui, service, reload, lambda _: reload(), rule),
                          actions, primary=True)
                ui.button("Delete rule", remove, actions)
            ui.button("Rule triggers", partial(self.groups, service, reload, rule), actions)
            note(ui, f"{service.name}   ·   {service.environment.value}")
            ttk.Label(ui.content, text=rule.name, style="Heading.TLabel", wraplength=630).pack(anchor="w")
            note(ui, "Enabled" if rule.is_enabled else "Off")
            note(ui, f"{condition(rule)}   ·   Threshold {rule.threshold} in {rule.window_seconds} s")
            note(ui, f"Deduplication window   {rule.dedup_window_seconds} s")

        ui.request(partial(ui.api.rule, service.id, rule_id), loaded)

    def groups(self, service, back, rule=None, offset=0):
        ui = self.ui
        navigate = partial(self.groups, service, back, rule)
        reload = partial(navigate, offset)
        ui.screen("Trigger groups", back, section="Services")
        scope = f"   ·   {rule.name}" if rule else ""
        note(ui, f"{service.name}   ·   {service.environment.value}{scope}")
        ui.button("Refresh", partial(ui.refresh_view, reload), bar(ui.content))

        def loaded(items):
            if not items:
                note(ui, "No triggers on this page.")
            rows = [
                (g.rule_name, condition(g), g.occurrence_count, event_time(g.first_seen_at), event_time(g.last_seen_at))
                for g in items[:PAGE_SIZE]
            ]
            columns = [("Rule", 140), ("Conditions", 155), ("Total", 65), ("First", 140), ("Last", 140)]
            action = table(ui.content, columns, rows, lambda n: self.group(service, items[n], reload))
            ui.pager(items, offset, navigate, action)

        ui.request(partial(ui.api.detection_groups, service.id, offset, rule.id if rule else None), loaded)

    def group(self, service, group, back, offset=0):
        ui = self.ui
        navigate = partial(self.group, service, group, back)
        reload = partial(navigate, offset)
        ui.screen(caption(group.rule_name), back, section="Services")
        note(ui, f"{service.name}   ·   {service.environment.value}   ·   Triggers in group   {group.occurrence_count}")
        if group.incident_id is not None:
            def open_incident():
                ui.request(partial(ui.api.incident, group.incident_id), lambda item: ui.incident(item, parent=reload))

            ui.button("Open incident", open_incident, bar(ui.content), primary=True)

        def loaded(items):
            rows = [
                (event_time(d.triggered_at), d.rule_name, condition(d), d.threshold, d.window_seconds,
                 d.dedup_window_seconds) for d in items[:PAGE_SIZE]
            ]
            columns = [("Event", 145), ("Rule", 130), ("Conditions", 145), ("Threshold", 65),
                       ("Window (s)", 75), ("Grouping (s)", 120)]
            table(ui.content, columns, rows, None)
            ui.pager(items, offset, navigate, None)

        ui.request(partial(ui.api.detections, service.id, group.group_id, offset), loaded)
