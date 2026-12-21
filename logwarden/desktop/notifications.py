from functools import partial
from tkinter import ttk

from logwarden.auth.permissions import Permission
from logwarden.desktop.api import PAGE_SIZE, ApiError, SessionExpired
from logwarden.desktop.usage_view import show_usage
from logwarden.desktop.widgets import local_time, table, text_panel
from logwarden.investigations.usage import UsagePeriod
from logwarden.notifications.enums import NotificationKind

POLL_MS = 15_000
LABELS = {
    NotificationKind.BUDGET_WARNING: "Бюджет близок к лимиту",
    NotificationKind.BUDGET_EXHAUSTED: "Бюджет исчерпан",
    NotificationKind.BUDGET_BLOCKED: "Недостаточно бюджета",
    NotificationKind.INCIDENT_CREATED: "Новый инцидент",
    NotificationKind.INCIDENT_ACKNOWLEDGED: "Инцидент принят в работу",
    NotificationKind.INCIDENT_RESOLVED: "Инцидент закрыт",
    NotificationKind.INCIDENT_REOPENED: "Инцидент открыт повторно",
    NotificationKind.INVESTIGATION_COMPLETED: "Расследование завершено",
    NotificationKind.INVESTIGATION_FAILED: "Ошибка расследования",
}


def notification_label(item):
    if item.local_fallback:
        return "Локальный отчёт готов"
    return LABELS[item.kind]


def budget_scope(budget):
    return "Суточный" if budget.period == "day" else "Месячный"


def show_budget(ui, item, back):
    budget = item.budget
    ui.screen(LABELS[item.kind], back, section="Уведомления")
    period = UsagePeriod.TODAY if budget.period == "day" else UsagePeriod.MONTH
    label = "Расходы AI за сегодня" if period == UsagePeriod.TODAY else "Расходы AI за текущий месяц"
    ui.button(label, partial(ui.refresh_view, partial(show_usage, ui, period)), primary=True)
    text = text_panel(ui.content, ui.family)
    start = budget.starts_on.strftime("%d.%m.%Y" if budget.period == "day" else "%m.%Y")
    text.insert("end", f"{budget_scope(budget)} бюджет OpenRouter · {start} UTC\n", "heading")
    text.insert("end", f"На момент события занято {budget.used:f} из {budget.limit:f} кред. с учётом резервов.\n")
    if budget.requested is not None:
        text.insert("end", f"Для запроса требовалось {budget.requested:f} кред. Запрос не отправлен.\n")
    text.insert("end", "После ответа модели резерв может уменьшиться. В расходах AI видны подтверждённые суммы.\n")
    text.insert("end", f"Время уведомления · {local_time(item.created_at)}")
    text.configure(state="disabled")


class NotificationCenter:
    def __init__(self, desktop, header):
        self.ui = desktop
        self.button = ttk.Button(header, command=lambda: desktop.refresh_view(self.show))
        self.timer = None

    def start(self):
        self.stop()
        self.button.configure(text="Уведомления", style="TButton")
        self.button.pack(side="right", padx=(0, 10))
        self.refresh_count()

    def stop(self):
        if self.timer is not None:
            self.ui.root.after_cancel(self.timer)
            self.timer = None
        self.button.pack_forget()

    def refresh_count(self):
        if self.timer is not None:
            self.ui.root.after_cancel(self.timer)
        api = self.ui.api
        future = self.ui.pool.submit(api.unread_count)

        def finish():
            self.timer = None
            if api is not self.ui.api:
                return
            if not future.done():
                self.timer = self.ui.root.after(80, finish)
                return
            try:
                count = future.result()
            except SessionExpired as exc:
                self.ui.connection(str(exc))
                return
            except ApiError:
                self.button.configure(text="Уведомления · ?", style="TButton")
            else:
                number = str(count) if count <= 99 else "99+"
                self.button.configure(
                    text=f"Уведомления · {number}" if count else "Уведомления",
                    style="Primary.TButton" if count else "TButton",
                )
            self.timer = self.ui.root.after(POLL_MS, self.refresh_count)

        self.timer = self.ui.root.after(60, finish)

    def show(self, offset=0, unread_only=False):
        ui = self.ui
        api = ui.api
        reload = partial(self.show, offset, unread_only)
        ui.screen("Уведомления", section="Уведомления")
        bar = ttk.Frame(ui.content)
        bar.pack(fill="x")
        label = "Показать все" if unread_only else "Только непрочитанные"
        ui.button(label, lambda: self.show(0, not unread_only), bar)
        ui.button("Обновить", partial(ui.refresh_view, reload), bar)

        def loaded(items):
            if not items and offset:
                self.show(max(0, offset - PAGE_SIZE), unread_only)
                return
            if not items:
                text = "Непрочитанных уведомлений нет." if unread_only else "Пока нет уведомлений."
                ttk.Label(ui.content, text=text).pack(anchor="w", pady=16)
                return
            page = items[:PAGE_SIZE]
            unread = [item.id for item in page if item.read_at is None]
            if unread:
                def mark_page():
                    ui.request(partial(api.mark_read, unread), lambda _: self.show(offset, unread_only))

                ui.button("Прочитать страницу", mark_page, bar)
            rows = [
                ("Новое" if item.read_at is None else "", notification_label(item),
                 budget_scope(item.budget) if item.budget else item.service_name,
                 item.error_code or "—", local_time(item.created_at))
                for item in page
            ]
            columns = [("Статус", 78), ("Событие", 245), ("Сервис / бюджет", 155), ("HTTP", 65), ("Время", 145)]
            action = table(ui.content, columns, rows, lambda n: self.open(page[n], reload))
            ui.pager(items, offset, partial(self.show, unread_only=unread_only), action)

        self.refresh_count()
        ui.request(partial(api.notifications, offset, unread_only), loaded)

    def open(self, item, back):
        ui = self.ui
        api = ui.api
        show_run = item.investigation_id is not None and api.allows(Permission.INVESTIGATION_READ)

        def load():
            if item.budget:
                api.refresh_profile()
                if not api.allows(Permission.AI_USAGE_READ):
                    return None
                target = item
            else:
                target = api.detail(item.investigation_id) if show_run else api.incident(item.incident_id)
            if item.read_at is None:
                api.mark_read([item.id])
            return target

        def loaded(target):
            self.refresh_count()
            if item.budget:
                ui.show_profile(api.profile)
                if target is None:
                    return back()
                show_budget(ui, item, back)
            elif show_run:
                ui.run(target.id, back, target)
            else:
                ui.incident(target, parent=back)

        ui.request(load, loaded)
