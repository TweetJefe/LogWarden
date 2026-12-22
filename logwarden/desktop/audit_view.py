from datetime import datetime, timedelta
from functools import partial
from tkinter import ttk

from logwarden.audit.enums import AuditAction
from logwarden.audit.schemas import AuditFilters
from logwarden.auth.permissions import Permission
from logwarden.desktop.api import PAGE_SIZE
from logwarden.desktop.widgets import local_time, role_name, table, text_panel

ACTIONS = {
    AuditAction.USER_CREATED: "Member added",
    AuditAction.USER_RENAMED: "Username changed",
    AuditAction.ROLE_CHANGED: "Role changed",
    AuditAction.USER_DISABLED: "Account blocked",
    AuditAction.USER_ENABLED: "Account unblocked",
    AuditAction.PASSWORD_RESET: "Password reset",
    AuditAction.SESSION_REVOKED: "Session ended",
    AuditAction.SESSIONS_REVOKED: "All sessions ended",
}
ALL = "All actions"


def describe(event):
    data = event.details
    changes = []
    if data.username:
        changes.append(f"{data.previous_username} → {data.username}" if data.previous_username else data.username)
    if data.role:
        role = role_name(data.role)
        changes.append(f"{role_name(data.previous_role)} → {role}" if data.previous_role else role)
    if data.is_active is not None:
        changes.append("Active" if data.is_active else "Blocked")
    if data.revoked_sessions is not None:
        changes.append(f"Sessions ended · {data.revoked_sessions}")
    return " · ".join(changes)


def date_bound(value, *, end=False):
    if not value:
        return None
    local = datetime.strptime(value, "%d.%m.%Y")
    if end:
        local += timedelta(days=1)
    return local.astimezone()


def show_event(ui, event, back):
    ui.screen("Audit event", back, section="Audit log")
    text = text_panel(ui.content, ui.family)
    for title, value in (
        (ACTIONS[event.action], describe(event)),
        ("Event time", event.created_at.astimezone().strftime("%d.%m.%Y %H:%M:%S %z")),
        ("Actor", event.actor_id or "System"),
        ("Member", event.target_user_id),
        ("Event ID", event.id),
    ):
        text.insert("end", title + "\n", "heading")
        text.insert("end", f"{value}\n")
    text.configure(state="disabled")


def show_audit(ui, offset=0, *, action=ALL, actor="", target="", start="", end="", back=None):
    if not ui.api.allows(Permission.AUDIT_READ):
        return ui.incidents()
    ui.screen("Audit log", back, section="Audit log")
    options = {label: key for key, label in ACTIONS.items()}

    def filters(selected, source, member, lower, upper, skip):
        return AuditFilters(
            action=options.get(selected), actor_id=source or None, target_user_id=member or None,
            created_from=date_bound(lower), created_to=date_bound(upper, end=True),
            offset=skip, limit=PAGE_SIZE + 1,
        )

    def apply(event=None):
        if ui.busy:
            return
        selected = actions.get()
        source, member, lower, upper = [field.get().strip() for field in entries]
        try:
            filters(selected, source, member, lower, upper, 0)
        except (ValueError, OverflowError, OSError):
            ui.notice.set("Check the UUIDs and dates (DD.MM.YYYY). The start date must be on or before the end date.")
            return
        show_audit(ui, action=selected, actor=source, target=member, start=lower, end=upper, back=back)

    fields = ttk.Frame(ui.content)
    fields.pack(fill="x")
    entries = []
    for i, (label, value, width) in enumerate((
        ("Actor · UUID", actor, 18), ("Member · UUID", target, 18),
        ("From · DD.MM.YYYY", start, 13), ("To · DD.MM.YYYY", end, 13),
    )):
        fields.columnconfigure(i, weight=1 if i < 2 else 0)
        ttk.Label(fields, text=label, style="Muted.TLabel").grid(row=0, column=i, sticky="w")
        field = ttk.Entry(fields, width=width)
        field.grid(row=1, column=i, sticky="ew", padx=(0, 7), pady=(3, 8))
        field.insert(0, value)
        field.bind("<Return>", apply)
        entries.append(field)

    bar = ttk.Frame(ui.content)
    bar.pack(fill="x")
    actions = ttk.Combobox(bar, values=[ALL, *options], state="readonly", width=27)
    actions.set(action)
    actions.pack(side="left", padx=(0, 8))
    ui.button("Apply", apply, bar, primary=True)
    ui.button("Reset", lambda: show_audit(ui, back=back), bar)
    navigate = partial(show_audit, ui, action=action, actor=actor, target=target, start=start, end=end, back=back)
    current = partial(navigate, offset)
    ui.button("Refresh", partial(ui.refresh_view, current), bar)

    def label(user_id):
        if user_id is None:
            return "System"
        return "You" if user_id == ui.api.profile.id else str(user_id)[-8:]

    def loaded(events):
        if not events:
            ttk.Label(ui.content, text="No events match these filters.").pack(anchor="w", pady=12)
        rows = [
            (local_time(e.created_at), ACTIONS[e.action], label(e.actor_id), label(e.target_user_id), describe(e))
            for e in events[:PAGE_SIZE]
        ]
        selected = table(ui.content, [
            ("Time", 160), ("Action", 185), ("Actor", 115), ("Member", 110), ("Changes", 225),
        ], rows, lambda n: show_event(ui, events[n], current))
        ui.pager(events, offset, navigate, selected)

    query = filters(action, actor, target, start, end, offset)
    ui.request(partial(ui.api.audit_events, query), loaded)
