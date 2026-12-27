from functools import partial
from tkinter import ttk

from logwarden.auth.permissions import Permission
from logwarden.desktop.widgets import PROVIDERS, table
from logwarden.investigations.usage import UsagePeriod, UsageTotals

PERIODS = {
    UsagePeriod.TODAY: "Today",
    UsagePeriod.WEEK: "7 days",
    UsagePeriod.MONTH: "This month",
}
AGENTS = {"log": "Logs", "git": "Git", "api": "API", "code": "Code", "investigator": "Investigator"}


def credits(row: UsageTotals) -> str:
    if row.reported_credits is None:
        return "—"
    return f"{row.reported_credits.normalize():f}"


def tokens(value: int | None) -> str:
    return f"{value:,}" if value is not None else "—"


def usage_table(parent, label, entries):
    columns = [(label, 203), ("Runs", 80), ("Requests", 85), ("Input", 83), ("Output", 83), ("Credits", 115)]
    rows = [
        (name, row.investigations, row.http_attempts, tokens(row.input_tokens), tokens(row.output_tokens), credits(row))
        for name, row in entries
    ]
    if rows:
        table(parent, columns, rows, None)
    else:
        ttk.Label(parent, text="No data for this period.", style="Muted.TLabel").pack(pady=18)


def show_usage(ui, period=UsagePeriod.MONTH, provider=None, connection=None):
    if not ui.api.allows(Permission.AI_USAGE_READ):
        return ui.incidents()
    choices = {"all": "All providers", **PROVIDERS}
    label = connection.name if connection else choices[provider or "openrouter"]
    back = partial(ui.models.provider, connection) if connection else None
    ui.screen(f"AI usage · {label}", back, section="AI usage")
    bar = ttk.Frame(ui.content)
    bar.pack(fill="x")
    if not connection:
        selector = ttk.Combobox(bar, state="readonly", values=list(choices.values()), width=20)
        selector.set(label)
        selector.pack(side="left", padx=(0, 8))
        selector.bind("<<ComboboxSelected>>", lambda _: show_usage(ui, period, list(choices)[selector.current()]))
    reload_page = partial(show_usage, ui, provider=provider, connection=connection)
    for key, title in PERIODS.items():
        ui.button(title, partial(reload_page, key), bar, primary=key == period)
    ui.button("Refresh", partial(reload_page, period), bar)

    def load():
        data = ui.api.ai_usage(period, provider, connection.id if connection else None)
        names = {}
        if data.by_connection and not connection and ui.api.allows(Permission.PROVIDER_MANAGE):
            names = {p.id: p.name for p in ui.api.providers()}
        return data, names

    def render(result):
        data, names = result
        total = data.totals
        dates = f"{data.start:%d.%m.%Y} — {data.end:%d.%m.%Y %H:%M} UTC"
        ttk.Label(ui.content, text=f"By completion time · {dates}", style="Muted.TLabel").pack(
            anchor="w", pady=(10, 4),
        )
        if not total.investigations:
            message = "No investigations in this period." if provider == "all" else f"No investigations using {label} in this period."
            ttk.Label(ui.content, text=message, wraplength=630).pack(anchor="w", pady=12)
            return
        ttk.Label(
            ui.content, style="Heading.TLabel",
            text=f"{credits(total)} credits    ·    Input {tokens(total.input_tokens)}    ·    Output {tokens(total.output_tokens)}",
        ).pack(anchor="w", pady=(3, 5))
        summary = (
            f"Investigations {total.investigations}    ·    Automatic {total.automatic}    ·    Failed {total.failed}"
        )
        if total.blocked_steps:
            summary += f"    ·    Blocked steps {total.blocked_steps}"
        if total.input_bytes:
            summary += f"    ·    Bytes sent {tokens(total.input_bytes)}"
        if total.local_fallbacks:
            summary += f"    ·    Local reports {total.local_fallbacks}"
        ttk.Label(ui.content, text=summary, wraplength=650).pack(anchor="w")
        coverage = f"Cost reported for {total.priced_attempts} of {total.http_attempts} requests"
        if total.steps_without_tokens:
            coverage += f"  ·  Steps without token data {total.steps_without_tokens}"
        if total.missing_metrics:
            coverage += f"  ·  Missing metrics {total.missing_metrics}"
        ttk.Label(ui.content, text=coverage, style="Muted.TLabel", wraplength=650).pack(anchor="w", pady=(4, 8))
        tabs = ttk.Notebook(ui.content)
        tabs.pack(fill="both", expand=True)
        models, agents = ttk.Frame(tabs), ttk.Frame(tabs)
        tabs.add(models, text="By model")
        tabs.add(agents, text="By agent")
        usage_table(models, "Model", [
            (f"{PROVIDERS[row.model_provider]} · {row.model_name}" if provider == "all" else row.model_name, row)
            for row in data.by_model
        ])
        if provider == "all" and data.by_provider:
            providers = ttk.Frame(tabs)
            tabs.add(providers, text="By provider")
            usage_table(providers, "Provider", [(PROVIDERS[row.model_provider], row) for row in data.by_provider])
        if data.by_connection and not connection:
            connections = ttk.Frame(tabs)
            tabs.add(connections, text="By connection")
            usage_table(connections, "Connection", [
                (names.get(row.provider_id, f"{PROVIDERS[row.model_provider]} · {str(row.provider_id)[:8]}"), row)
                for row in data.by_connection
            ])
        usage_table(agents, "Agent", [(AGENTS.get(row.stage, row.stage), row) for row in data.by_agent])
        ui.notice.set("Only reported costs and token counts are shown. A dash indicates missing data.")

    ui.request(load, render)
