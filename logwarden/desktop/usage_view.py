from functools import partial
from tkinter import ttk

from logwarden.auth.permissions import Permission
from logwarden.desktop.widgets import table
from logwarden.investigations.usage import UsagePeriod, UsageTotals

PERIODS = {
    UsagePeriod.TODAY: "Сегодня",
    UsagePeriod.WEEK: "7 дней",
    UsagePeriod.MONTH: "Этот месяц",
}
AGENTS = {"log": "Логи", "git": "Git", "api": "API", "investigator": "Расследователь"}


def credits(row: UsageTotals) -> str:
    if row.reported_credits is None:
        return "—"
    return f"{row.reported_credits.normalize():f}".replace(".", ",")


def tokens(value: int | None) -> str:
    return f"{value:,}".replace(",", " ") if value is not None else "—"


def usage_table(parent, label, entries):
    columns = [(label, 203), ("Запуски", 80), ("Запросы", 85), ("Вход", 83), ("Выход", 83), ("Кредиты", 115)]
    rows = [
        (name, row.investigations, row.http_attempts, tokens(row.input_tokens), tokens(row.output_tokens), credits(row))
        for name, row in entries
    ]
    if rows:
        table(parent, columns, rows, None)
    else:
        ttk.Label(parent, text="За этот период данных нет.", style="Muted.TLabel").pack(pady=18)


def show_usage(ui, period=UsagePeriod.MONTH):
    if not ui.api.allows(Permission.AI_USAGE_READ):
        return ui.incidents()
    ui.screen("Расходы AI · OpenRouter", section="Расходы AI")
    bar = ttk.Frame(ui.content)
    bar.pack(fill="x")
    for key, label in PERIODS.items():
        ui.button(label, partial(show_usage, ui, key), bar, primary=key == period)
    ui.button("Обновить", partial(show_usage, ui, period), bar)

    def render(data):
        total = data.totals
        dates = f"{data.start:%d.%m.%Y} — {data.end:%d.%m.%Y %H:%M} UTC"
        ttk.Label(ui.content, text=f"По времени завершения · {dates}", style="Muted.TLabel").pack(
            anchor="w", pady=(10, 4),
        )
        if not total.investigations:
            ttk.Label(ui.content, text="За этот период расследований с OpenRouter нет.").pack(anchor="w", pady=12)
            return
        ttk.Label(
            ui.content, style="Heading.TLabel",
            text=f"{credits(total)} кред.    ·    Вход {tokens(total.input_tokens)}    ·    Выход {tokens(total.output_tokens)}",
        ).pack(anchor="w", pady=(3, 5))
        summary = (
            f"Расследований {total.investigations}    ·    Автоматических {total.automatic}    ·    С ошибкой {total.failed}"
        )
        if total.local_fallbacks:
            summary += f"    ·    Локальных отчётов {total.local_fallbacks}"
        ttk.Label(ui.content, text=summary, wraplength=650).pack(anchor="w")
        coverage = f"Цена известна для {total.priced_attempts} из {total.http_attempts} запросов"
        if total.steps_without_tokens:
            coverage += f"  ·  Этапов без данных о токенах {total.steps_without_tokens}"
        if total.missing_metrics:
            coverage += f"  ·  Без метрик {total.missing_metrics}"
        ttk.Label(ui.content, text=coverage, style="Muted.TLabel", wraplength=650).pack(anchor="w", pady=(4, 8))
        tabs = ttk.Notebook(ui.content)
        tabs.pack(fill="both", expand=True)
        models, agents = ttk.Frame(tabs), ttk.Frame(tabs)
        tabs.add(models, text="По моделям")
        tabs.add(agents, text="По агентам")
        usage_table(models, "Модель", [(row.model_name, row) for row in data.by_model])
        usage_table(agents, "Агент", [(AGENTS.get(row.stage, row.stage), row) for row in data.by_agent])
        ui.notice.set("Показаны только известные суммы и токены. Прочерк означает отсутствие данных.")

    ui.request(partial(ui.api.ai_usage, period), render)
