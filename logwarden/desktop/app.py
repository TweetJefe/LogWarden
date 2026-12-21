import os
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from tempfile import NamedTemporaryFile
from tkinter import filedialog, ttk

from pydantic import ValidationError

from logwarden.auth.permissions import Permission
from logwarden.desktop.api import PAGE_SIZE, AccessDenied, ApiError, DesktopApi, SessionExpired
from logwarden.desktop.management import Management
from logwarden.desktop.monitoring import Monitoring
from logwarden.desktop.notifications import NotificationCenter
from logwarden.desktop.usage_view import show_usage
from logwarden.desktop.widgets import INK, PAPER, local_time, set_theme, table, text_panel
from logwarden.evidence.api import group_api_errors
from logwarden.incidents.schemas import IncidentCreate
from logwarden.investigations.metrics import AnalysisMetrics, ReportedCost
from logwarden.investigations.schemas import InvestigationCreate
from logwarden.reports.export import ReportFormat, render_report
from logwarden.reports.models import Report


MODEL_PROVIDERS = {
    "openrouter": "OpenRouter",
    "ollama": "Ollama",
    "openai-compatible": "OpenAI-совместимый сервер",
}


def run_status(run):
    if run.status == "pending" and run.queued_at:
        return "В очереди"
    return {"pending": "Готово к запуску", "running": "Идёт расследование",
            "completed": "Завершено", "failed": "Ошибка", "cancelled": "Отменено"}[run.status]


def format_cost(cost: ReportedCost | None, attempts: int) -> str:
    if cost is None:
        return "стоимость неизвестна"
    amount = f"{cost.credits.normalize():f}".replace(".", ",")
    if cost.attempts < attempts:
        return f"{amount} кред. · данные по {cost.attempts} из {attempts} попыток"
    return f"{amount} кред."


def format_agent_metrics(metrics: AnalysisMetrics, provider: str = "openrouter") -> str:
    def provider_of(step):
        return (step.model_provider or provider).casefold().replace("_", "-")

    cloud_steps = [step for step in metrics.steps if provider_of(step) == "openrouter"]
    names = {
        "log": "Логи", "git": "Git", "api": "API",
        "investigator": "Сопоставление гипотез", "report": "Сборка отчёта",
    }
    statuses = {"completed": "готово", "failed": "ошибка", "skipped": "пропущено"}
    attempts = sum(step.http_attempts for step in metrics.steps)
    cloud_attempts = sum(step.http_attempts for step in cloud_steps)
    mixed = attempts != cloud_attempts
    usage = str(attempts)
    if metrics.max_http_attempts is not None and not mixed:
        usage += f" из {metrics.max_http_attempts}"
    lines = [f"Время анализа {metrics.duration_ms} мс · HTTP-попыток {usage}"]
    if mixed and metrics.max_http_attempts is not None:
        lines.append(f"OpenRouter · HTTP-попыток {cloud_attempts} из {metrics.max_http_attempts}")
    for kind in sorted({provider_of(step) for step in metrics.steps if step.http_attempts}):
        if kind == "openrouter":
            lines.append(f"OpenRouter · {format_cost(metrics.cost, cloud_attempts)}")
        elif kind == "ollama":
            lines.append("Ollama · локальная модель")
        else:
            lines.append(f"{MODEL_PROVIDERS.get(kind, kind)} · стоимость не отслеживается")
    if metrics.max_cost is not None and metrics.accounted_cost is not None:
        used = f"{metrics.accounted_cost.normalize():f}".replace(".", ",")
        limit = f"{metrics.max_cost.normalize():f}".replace(".", ",")
        lines.append(f"Бюджет расследования с резервом · {used} из {limit} кред.")
        if metrics.accounted_cost > metrics.max_cost:
            lines.append("Расход превысил лимит расследования.")
    for name, cap in (("Суточный", metrics.max_daily_cost), ("Месячный", metrics.max_monthly_cost)):
        if cap is not None:
            amount = f"{cap.normalize():f}".replace(".", ",")
            lines.append(f"{name} бюджет установки (UTC) · {amount} кред.")
    if metrics.run_timeout_seconds is not None:
        lines.append(f"Общий лимит времени OpenRouter {metrics.run_timeout_seconds} с")
    prefix = "OpenRouter · " if mixed else ""
    if metrics.max_input_bytes is not None:
        used = sum(step.input_bytes or 0 for step in cloud_steps)
        lines.append(f"{prefix}Объём запросов {used} из {metrics.max_input_bytes} байт")
    if metrics.max_output_tokens is not None:
        accounted = sum(step.accounted_output_tokens for step in cloud_steps)
        lines.append(f"{prefix}Учтено выходных токенов с резервом {accounted} из {metrics.max_output_tokens}")
    for step in metrics.steps:
        parts = [names[step.stage], statuses[step.status], f"{step.duration_ms} мс"]
        if step.fallback_index:
            reason = {"network": "ошибка сети", "timeout": "таймаут"}.get(step.fallback_trigger)
            if reason is None:
                reason = (step.fallback_trigger or "").replace("http_", "HTTP ")
            parts.append(f"Резервная модель №{step.fallback_index} · {reason}")
        if step.model_provider and step.model_name:
            kind = provider_of(step)
            parts.append(f"{MODEL_PROVIDERS.get(kind, kind)} · {step.model_name}")
        if step.blocked_cost is not None:
            amount = f"{step.blocked_cost.normalize():f}".replace(".", ",")
            scope = {
                "day": "суточный бюджет", "month": "месячный бюджет", "provider": "бюджет подключения",
            }.get(step.blocked_cost_scope, "бюджет расследования")
            parts.append(f"{scope} · недостаточно средств для резерва {amount} кред.")
        if step.deadline_exceeded:
            parts.append("истёк общий лимит времени")
        if step.limit_blocked:
            parts.append("исчерпан лимит запросов")
        if step.blocked_input_bytes is not None:
            parts.append(f"запрос на {step.blocked_input_bytes} байт превышает остаток лимита")
        if step.output_limit_blocked:
            parts.append("недостаточно выходных токенов")
        if step.prompt_version:
            parts.append(step.prompt_version)
        if step.http_attempts:
            parts.append(f"HTTP-попыток {step.http_attempts}")
            if provider_of(step) == "openrouter":
                parts.append(format_cost(step.cost, step.http_attempts))
            if step.input_bytes is not None:
                parts.append(f"{step.input_bytes} байт")
            if step.input_tokens is None or step.output_tokens is None:
                parts.append("расход токенов неизвестен")
            else:
                parts.append(f"токены на входе {step.input_tokens}, на выходе {step.output_tokens}")
        reserved = step.accounted_output_tokens - (step.output_tokens or 0)
        if reserved > 0:
            parts.append(f"резерв без подтверждения {reserved}")
        lines.append(" · ".join(parts))
    return "\n".join(lines) + "\n"


class Desktop:
    def __init__(self, root):
        self.root = root
        root.title("LogWarden")
        root.geometry("1000x690")
        root.minsize(720, 510)
        root.configure(background=PAPER)
        self.family = set_theme(root)
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="logwarden-http")
        self.page = 0
        self.busy = False
        self.timer = None
        self.api = None
        self.incident_offset = 0
        self.management = Management(self)
        self.monitoring = Monitoring(self)
        self.address = tk.StringVar(value=os.environ.get("LOGWARDEN_API_URL", "http://127.0.0.1:8000"))
        self.notice = tk.StringVar()
        header = tk.Frame(root, bg=INK, padx=22, pady=10)
        header.pack(fill="x")
        tk.Label(header, text="LogWarden", fg="white", bg=INK,
                 font=(self.family, 15, "bold")).pack(side="left")
        self.server = ttk.Button(header, text="Вход", command=self.logout, state="disabled")
        self.server.pack(side="right")
        self.notifications = NotificationCenter(self, header)
        self.content = ttk.Frame(root, padding=(24, 16))
        ttk.Label(root, textvariable=self.notice, padding=(24, 7), wraplength=660,
                  style="Muted.TLabel").pack(side="bottom", fill="x")
        self.content.pack(fill="both", expand=True)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.connection()

    def close(self):
        self.notifications.stop()
        self.page += 1
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.root.destroy()

    def navigation(self, section, back):
        bar = ttk.Frame(self.content)
        bar.pack(fill="x", pady=(0, 12))
        pages = [("Инциденты", self.incidents)]
        if self.api.allows(Permission.SERVICE_READ):
            pages.append(("Сервисы", self.monitoring.services))
        if self.api.allows(Permission.USER_READ):
            pages.append(("Команда", self.management.team))
        if self.api.allows(Permission.AUDIT_READ):
            pages.append(("Журнал действий", self.management.audit))
        if self.api.allows(Permission.AI_USAGE_READ):
            pages.append(("Расходы AI", partial(show_usage, self)))
        pages.append(("Мой профиль", self.management.profile))
        for label, open_page in pages:
            style = "Selected.Nav.TButton" if label == section else "Nav.TButton"
            ttk.Button(bar, text=label, style=style, command=partial(self.refresh_view, open_page)).pack(
                side="left", padx=(0, 4),
            )
        if back:
            ttk.Button(bar, text="‹  Назад", command=lambda: None if self.busy else back()).pack(side="right")

    def screen(self, title, back=None, *, section="Инциденты"):
        self.page += 1
        self.busy = False
        if self.timer is not None:
            self.root.after_cancel(self.timer)
            self.timer = None
        for widget in self.content.winfo_children():
            widget.destroy()
        self.notice.set("")
        if getattr(self.api, "profile", None) is not None:
            self.navigation(section, back)
        elif back:
            ttk.Button(self.content, text="‹  Назад", command=back).pack(anchor="w", pady=(0, 7))
        ttk.Label(self.content, text=title, style="Title.TLabel").pack(anchor="w", pady=(0, 10))

    def request(self, work, done):
        if self.busy:
            return
        self.busy = True
        self.notice.set("Запрос к серверу…")
        page = self.page
        future = self.pool.submit(work)

        def finish():
            if self.page != page:
                return
            if not future.done():
                self.root.after(70, finish)
                return
            self.busy = False
            try:
                value = future.result()
            except SessionExpired as exc:
                self.connection()
                self.notice.set(str(exc))
                return
            except AccessDenied as exc:
                if work == self.api.refresh_profile:
                    self.connection(str(exc))
                else:
                    self.refresh_view(self.incidents)
                return
            except ApiError as exc:
                self.notice.set(str(exc))
                return
            self.notice.set("")
            done(value)

        self.root.after(30, finish)

    def entry(self, label, default=""):
        ttk.Label(self.content, text=label).pack(anchor="w", pady=(8, 3))
        field = ttk.Entry(self.content, width=58)
        field.insert(0, default)
        field.pack(anchor="w", ipady=3)
        return field

    def button(self, label, action, parent=None, primary=False):
        button = ttk.Button(parent or self.content, text=label, command=action,
                            style="Primary.TButton" if primary else "TButton")
        if parent is None:
            button.pack(anchor="w", pady=(12, 0))
        else:
            button.pack(side="left", padx=(0, 6))
        return button

    def logout(self):
        if self.api is None:
            return
        api = self.api
        self.notifications.stop()
        self.screen("Выход из LogWarden")
        self.server.configure(state="disabled")

        def disconnect():
            try:
                api.logout()
            except ApiError:
                return "Локальный выход выполнен. Сервер не подтвердил завершение сессии."
            return ""

        self.request(disconnect, self.connection)

    def connection(self, message=""):
        self.notifications.stop()
        self.api = None
        self.server.configure(text="Вход", state="disabled")
        self.screen("Вход в LogWarden")
        self.notice.set(message)
        ttk.Label(self.content, text="Адрес сервера").pack(anchor="w", pady=(8, 3))
        field = ttk.Entry(self.content, textvariable=self.address, width=58)
        field.pack(anchor="w", ipady=3)
        username = self.entry("Имя пользователя")
        password = self.entry("Пароль")
        password.configure(show="•")
        username.focus_set()

        def connect(event=None):
            if self.busy:
                return
            name, secret = username.get().strip(), password.get()
            if not name or not secret:
                self.notice.set("Введите имя пользователя и пароль.")
                return
            try:
                candidate = DesktopApi(self.address.get())
            except AccessDenied as exc:
                if work == self.api.refresh_profile:
                    self.connection(str(exc))
                else:
                    self.refresh_view(self.incidents)
                return
            except ApiError as exc:
                self.notice.set(str(exc))
                return
            password.delete(0, "end")

            def authenticate():
                candidate.check()
                return candidate.login(name, secret)

            def connected(profile):
                self.api = candidate
                self.notifications.start()
                self.show_profile(profile)
                self.incident_offset = 0
                self.incidents()

            self.request(authenticate, connected)

        field.bind("<Return>", lambda _: username.focus_set())
        username.bind("<Return>", lambda _: password.focus_set())
        password.bind("<Return>", connect)
        self.button("Войти", connect, primary=True)

    def show_profile(self, profile):
        name = profile.username if len(profile.username) <= 28 else profile.username[:27] + "…"
        self.server.configure(text=f"{name} · {profile.role.value} · Выйти", state="normal")

    def refresh_view(self, redraw):
        def refreshed(profile):
            self.show_profile(profile)
            redraw()

        self.request(self.api.refresh_profile, refreshed)

    def pager(self, items, offset, navigate, open_selected, label="Открыть"):
        bar = ttk.Frame(self.content)
        bar.pack(fill="x")
        if items and open_selected:
            self.button(label, open_selected, bar, primary=True)
        if offset:
            self.button("Предыдущие", lambda: navigate(max(0, offset - PAGE_SIZE)), bar)
        if len(items) > PAGE_SIZE:
            self.button("Следующие", lambda: navigate(offset + PAGE_SIZE), bar)
        if items:
            ttk.Label(bar, text=f"{offset + 1}–{offset + min(PAGE_SIZE, len(items))}",
                      style="Muted.TLabel").pack(side="right")

    def incidents(self, offset=None):
        if offset is not None:
            self.incident_offset = offset
        offset = self.incident_offset
        self.screen("Инциденты")
        bar = ttk.Frame(self.content)
        bar.pack(fill="x")
        if self.api.allows(Permission.INCIDENT_CREATE):
            self.button("Новый инцидент", self.new_incident, bar, primary=True)
        self.button("Обновить", partial(self.refresh_view, self.incidents), bar)

        def loaded(items):
            if not items:
                ttk.Label(self.content, text="Инцидентов на этой странице нет.").pack(anchor="w", pady=12)
            rows = [
                (i.service_name, i.error_code if i.error_code is not None else "—", i.description, local_time(i.created_at))
                for i in items[:PAGE_SIZE]
            ]
            action = table(self.content, [("Сервис", 150), ("HTTP", 68), ("Описание", 350), ("Создан", 145)],
                           rows, lambda n: self.incident(items[n]))
            self.pager(items, offset, self.incidents, action)

        self.request(partial(self.api.incidents, offset), loaded)

    def new_incident(self):
        self.screen("Новый инцидент", self.incidents)
        name = self.entry("Сервис")
        code = self.entry("Код HTTP", "500")
        description = self.entry("Описание")

        def save():
            try:
                data = IncidentCreate(service_name=name.get(), error_code=code.get(), description=description.get())
            except ValidationError:
                self.notice.set("Введите сервис (до 100 символов), описание (до 2000) и код от 400 до 599.")
                return
            self.request(partial(self.api.create_incident, data), self.incident)

        self.button("Создать инцидент", save, primary=True)

    def incident(self, incident, offset=0, *, parent=None):
        self.screen(incident.service_name, parent or self.incidents)
        label = f"HTTP {incident.error_code}" if incident.error_code is not None else "Без HTTP-кода"
        ttk.Label(self.content, text=f"{label}   ·   {local_time(incident.created_at)}",
                  style="Muted.TLabel").pack(anchor="w")
        description = tk.Text(self.content, height=3, wrap="word", borderwidth=0,
                              background=PAPER, foreground=INK, font=(self.family, 10))
        description.insert("1.0", incident.description)
        description.configure(state="disabled")
        description.pack(fill="x", pady=(4, 10))
        ttk.Label(self.content, text="Расследования", style="Heading.TLabel").pack(anchor="w")
        back = partial(self.incident, incident, offset, parent=parent)
        bar = ttk.Frame(self.content)
        bar.pack(fill="x", pady=(8, 0))
        if self.api.allows(Permission.INVESTIGATION_CREATE):
            self.button("Новое расследование", lambda: self.new_run(incident, back), bar, primary=True)
        self.button("Обновить", partial(self.refresh_view, back), bar)

        def loaded(items):
            if not items:
                ttk.Label(self.content, text="На этой странице пока нет расследований.").pack(anchor="w", pady=8)
            rows = [(local_time(r.created_at), run_status(r), r.model_provider, r.model_name)
                    for r in items[:PAGE_SIZE]]
            can_open = self.api.allows(Permission.INVESTIGATION_READ)
            action = table(self.content, [("Создано", 145), ("Статус", 160), ("Провайдер", 120), ("Модель", 250)],
                           rows, (lambda n: self.run(items[n].id, back)) if can_open else None)
            self.pager(items, offset, partial(self.incident, incident, parent=parent), action if can_open else None)

        self.request(partial(self.api.runs, incident.id, offset), loaded)

    def new_run(self, incident, back):
        self.screen("Новое расследование", back)
        ttk.Label(self.content, text=incident.service_name, style="Muted.TLabel").pack(anchor="w")
        mode = tk.StringVar(value="local")
        ttk.Radiobutton(self.content, text="Локальный разбор ошибок", variable=mode, value="local").pack(anchor="w")
        for provider, name in MODEL_PROVIDERS.items():
            ttk.Radiobutton(self.content, text=f"ИИ-отчёт через {name}", variable=mode, value=provider).pack(anchor="w")
        hint = ttk.Label(self.content, style="Muted.TLabel", wraplength=700)
        hint.pack(anchor="w")
        model = self.entry("Идентификатор модели")
        descriptions = {
            "openrouter": "Пример модели — openai/gpt-4o-mini.",
            "ollama": "Пример модели — qwen2.5:7b.",
            "openai-compatible": "Укажите имя модели на сервере. Лимиты расходов OpenRouter здесь не действуют.",
        }
        selected = None

        def update_model(*_):
            nonlocal selected
            provider = mode.get()
            if provider == selected:
                return
            selected = provider
            model.configure(state="normal")
            model.delete(0, "end")
            self.notice.set("")
            if provider == "local":
                model.configure(state="disabled")
                hint.configure(text="Ошибки будут собраны из логов без обращения к языковой модели.")
                return
            hint.configure(text=(
                "Воркер отправит фрагменты логов на настроенный сервер. При анализе Git и API также передаются "
                "резюме сбоя, SHA, время и заголовки коммитов, методы, маршруты и статистика HTTP-ошибок. "
                + descriptions[provider]
            ))

        mode.trace_add("write", update_model)
        update_model()

        def create():
            model_name = "log-errors" if mode.get() == "local" else model.get().strip()
            if not model_name:
                self.notice.set(f"Введите идентификатор модели ({MODEL_PROVIDERS[mode.get()]}).")
                return
            data = InvestigationCreate(incident_id=incident.id, model_provider=mode.get(), model_name=model_name)
            self.request(partial(self.api.create_run, data), lambda run: self.run(run.id, back))

        self.button("Создать расследование", create, primary=True)

    def run(self, run_id, back, detail=None):
        reload = partial(self.run, run_id, back)
        self.screen("Расследование", back)
        bar = ttk.Frame(self.content)
        bar.pack(fill="x")
        self.button("Обновить", reload, bar)

        def loaded(run):
            mode = f"{run.model_provider} / {run.model_name}"
            if run.result and run.result.fallback_reason:
                mode = "Локальный отчёт вместо OpenRouter"
            ttk.Label(self.content, text=f"{run_status(run)}   ·   {mode}",
                      style="Heading.TLabel").pack(anchor="w", pady=(10, 2))
            if run.status == "pending" and run.queued_at is None:
                self.button("Запустить", lambda: self.request(partial(self.api.start, run.id), lambda _: reload()),
                            bar, primary=True)
            elif run.status in {"pending", "running"}:
                self.notice.set("Статус обновляется автоматически.")
                def poll():
                    self.timer = None
                    def refreshed(current):
                        if current == run:
                            self.notice.set("Статус обновляется автоматически.")
                            self.timer = self.root.after(2000, poll)
                        else:
                            self.run(run_id, back, current)
                    self.request(partial(self.api.detail, run_id), refreshed)
                self.timer = self.root.after(2000, poll)

            if run.result is not None or run.status in {"completed", "failed"}:
                self.button("Открыть снимок", lambda: self.evidence(run.id, reload), bar)
            report = run.exportable_report
            if report is not None:
                self.button("Сохранить Markdown", partial(self.save_report, report, ReportFormat.MARKDOWN), bar)
                self.button("Сохранить JSON", partial(self.save_report, report, ReportFormat.JSON), bar)
            text = text_panel(self.content, self.family)
            self.render_result(text, run, lambda n: self.evidence(run.id, reload, n))

        if detail is None:
            self.request(partial(self.api.detail, run_id), loaded)
        else:
            loaded(detail)

    def save_report(self, report: Report, file_format: ReportFormat):
        filename = filedialog.asksaveasfilename(
            parent=self.root, title="Сохранить отчёт", confirmoverwrite=True,
            initialfile=file_format.filename(report.context.investigation_id),
            defaultextension=file_format.extension,
            filetypes=[(file_format.name, "*" + file_format.extension)],
        )
        if not filename:
            return
        target = Path(filename)
        if target.suffix.lower() != file_format.extension:
            self.notice.set(f"Выберите файл с расширением {file_format.extension}.")
            return
        try:
            content = render_report(report, file_format)
            temporary = NamedTemporaryFile(dir=target.parent, delete=False)
            try:
                with temporary:
                    temporary.write(content)
                Path(temporary.name).replace(target)
            except OSError:
                Path(temporary.name).unlink(missing_ok=True)
                raise
        except OSError:
            self.notice.set("Не удалось сохранить отчёт. Проверьте доступ к файлу и свободное место.")
            return
        self.notice.set(f"Отчёт сохранён · {target.name}")

    def render_result(self, text, run, show_line):
        def link(n):
            tag = f"line-{n}"
            text.insert("end", f"Строка {n}", ("reference", tag))
            text.tag_bind(tag, "<Button-1>", lambda event: show_line(n))

        confidence = {"low": "низкая", "medium": "средняя", "high": "высокая"}

        def show_reference(ref):
            if ref in commits:
                commit = commits[ref]
                text.insert("end", f"{commit.commit_sha[:12]}  {commit.summary}\n")
            elif ref in requests:
                row = requests[ref]
                if row.line_number is not None:
                    link(row.line_number)
                text.insert("end", f"   {row.method} {row.route}   HTTP {row.status_code}\n")
            elif ref in lines:
                link(lines[ref])
                text.insert("end", "\n")

        def show_analysis(source, analysis, steps=()):
            titles = {
                "completed": f"Анализ {source}",
                "skipped": f"Анализ {source} пропущен",
                "failed": f"Ошибка анализа {source}",
            }
            text.insert("end", titles[analysis.status] + "\n", "heading")
            text.insert("end", analysis.summary + "\n")
            for finding in analysis.findings:
                text.insert("end", finding.explanation + "\n", "heading")
                text.insert("end", f"Уверенность: {confidence[finding.confidence]}\n")
                for ref in finding.evidence_ids:
                    show_reference(ref)
            for step in steps:
                text.insert("end", f"• {step}\n")

        def show_final_report(report):
            names = {"investigator": "возможных причин", "log": "логов", "git": "Git", "api": "API"}
            context = report.context
            text.insert("end", f"Итог расследования · {context.service_name}\n", "heading")
            text.insert("end", f"{local_time(context.window_start)} — {local_time(context.window_end)}\n")
            if report.assessment == "insufficient_evidence":
                text.insert("end", "Недостаточно данных для гипотезы о причине сбоя.\n")
            for index, section in enumerate(report.sections):
                show_analysis(names[section.source], section)
                if index == 0 and report.next_steps:
                    text.insert("end", "Что проверить дальше\n", "heading")
                    for step in report.next_steps:
                        text.insert("end", f"• {step}\n")

        def show_legacy_report(result):
            if result.root_cause_analysis:
                show_analysis("возможных причин", result.root_cause_analysis, result.root_cause_analysis.next_steps)
            if result.report:
                report = result.report
                title = "Недостаточно данных" if report.assessment == "insufficient_evidence" else "ИИ-отчёт"
                text.insert("end", title + "\n", "heading")
                text.insert("end", report.summary + "\n")
                for hypothesis in report.hypotheses:
                    text.insert("end", hypothesis.explanation + "\n", "heading")
                    text.insert("end", f"Уверенность: {confidence[hypothesis.confidence]}   ")
                    for n in hypothesis.line_numbers:
                        link(n)
                        text.insert("end", "   ")
                    text.insert("end", "\n")
                text.insert("end", "Что проверить дальше\n", "heading")
                for step in report.next_steps:
                    text.insert("end", f"• {step}\n")
            if result.git_analysis:
                show_analysis("Git", result.git_analysis, result.git_analysis.next_steps)
            if result.api_analysis:
                show_analysis("API", result.api_analysis, result.api_analysis.next_steps)

        if run.error_message:
            text.insert("end", run.error_message + "\n")
        result = run.result
        if result is not None:
            commits = {item.reference: item for item in result.git.commits} if result.git else {}
            requests = {row.reference: row for row in result.api_errors}
            lines = {f"log:{n}": n for n in result.report.analyzed_line_numbers} if result.report else {}
            if result.final_report:
                show_final_report(result.final_report)
            else:
                show_legacy_report(result)
            if result.agent_metrics:
                text.insert("end", "Выполнение агентов\n", "heading")
                text.insert("end", format_agent_metrics(result.agent_metrics, run.model_provider))
            if result.api_errors:
                text.insert("end", "HTTP-ошибки по маршрутам в снимке\n", "heading")
                for group in group_api_errors(result.api_errors):
                    first = group[0]
                    text.insert("end", f"{first.method} {first.route}   HTTP {first.status_code}   × {len(group)}   ")
                    if first.line_number is not None:
                        link(first.line_number)
                    text.insert("end", "\n")
            text.insert("end", f"Ошибки в снимке: {len(result.errors)}\n", "heading")
            text.insert("end", f"Проверено строк: {result.analyzed_lines}\n")
            for error in result.errors:
                link(error.line_number)
                text.insert("end", f"   {error.level}   {error.message}\n")
        text.configure(state="disabled")

    def evidence(self, run_id, back, line=None):
        self.screen("Снимок логов", back)
        self.button("Обновить", lambda: self.evidence(run_id, back, line))

        def loaded(snapshot):
            ttk.Label(self.content, text=f"{snapshot.source_path}   ·   {len(snapshot.lines)} из {snapshot.matched_count}",
                      style="Muted.TLabel").pack(anchor="w", pady=(8, 0))
            text = text_panel(self.content, self.family)
            target = None
            for item in snapshot.lines:
                start = text.index("end-1c")
                text.insert("end", f"{item.line_number}    {item.raw_line}\n")
                if item.line_number == line:
                    target = start
                    text.tag_add("highlight", start, "end-1c")
            if not snapshot.lines:
                text.insert("end", "В этом снимке нет строк.")
            text.configure(state="disabled")
            if target:
                text.see(target)
            elif line is not None:
                self.notice.set(f"Строка {line} отсутствует в снимке.")

        self.request(partial(self.api.evidence, run_id), loaded)


def main():
    root = tk.Tk()
    Desktop(root)
    root.mainloop()
