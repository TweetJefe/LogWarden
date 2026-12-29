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
from logwarden.desktop.models import Models
from logwarden.desktop.monitoring import Monitoring
from logwarden.desktop.notifications import NotificationCenter
from logwarden.desktop.run_form import show_run_form
from logwarden.desktop.servers import ServerManager
from logwarden.desktop.usage_view import show_usage
from logwarden.desktop.widgets import INK, PAPER, local_time, set_theme, table, text_panel
from logwarden.evidence.api import group_api_errors
from logwarden.incidents.schemas import IncidentCreate
from logwarden.investigations.metrics import AnalysisMetrics, ReportedCost
from logwarden.reports.export import ReportFormat, render_report
from logwarden.reports.models import Report


MODEL_PROVIDERS = {
    "openrouter": "OpenRouter",
    "ollama": "Ollama",
    "openai-compatible": "OpenAI-compatible server",
}


def run_status(run):
    if run.status == "pending" and run.queued_at:
        return "Queued"
    return {"pending": "Ready to start", "running": "Investigating",
            "completed": "Completed", "failed": "Failed", "cancelled": "Cancelled"}[run.status]


def format_cost(cost: ReportedCost | None, attempts: int) -> str:
    if cost is None:
        return "cost unknown"
    amount = f"{cost.credits.normalize():f}"
    if cost.attempts < attempts:
        return f"{amount} credits · {cost.attempts} of {attempts} attempts reported"
    return f"{amount} credits"


def format_agent_metrics(metrics: AnalysisMetrics, provider: str = "openrouter") -> str:
    def provider_of(step):
        return (step.model_provider or provider).casefold().replace("_", "-")

    cloud_steps = [step for step in metrics.steps if provider_of(step) == "openrouter"]
    names = {
        "log": "Logs", "git": "Git", "api": "API", "code": "Code",
        "investigator": "Hypothesis comparison", "report": "Report generation",
    }
    attempts = sum(step.http_attempts for step in metrics.steps)
    cloud_attempts = sum(step.http_attempts for step in cloud_steps)
    mixed = attempts != cloud_attempts
    usage = str(attempts)
    if metrics.max_http_attempts is not None and not mixed:
        usage += f" of {metrics.max_http_attempts}"
    lines = [f"Analysis time {metrics.duration_ms} ms · HTTP attempts {usage}"]
    if mixed and metrics.max_http_attempts is not None:
        lines.append(f"OpenRouter · HTTP attempts {cloud_attempts} of {metrics.max_http_attempts}")
    for kind in sorted({provider_of(step) for step in metrics.steps if step.http_attempts}):
        if kind == "openrouter":
            lines.append(f"OpenRouter · {format_cost(metrics.cost, cloud_attempts)}")
        elif kind == "ollama":
            lines.append("Ollama · local model")
        else:
            lines.append(f"{MODEL_PROVIDERS.get(kind, kind)} · cost not tracked")
    if metrics.max_cost is not None and metrics.accounted_cost is not None:
        used = f"{metrics.accounted_cost.normalize():f}"
        limit = f"{metrics.max_cost.normalize():f}"
        lines.append(f"Investigation budget including reserves · {used} of {limit} credits")
        if metrics.accounted_cost > metrics.max_cost:
            lines.append("Spending exceeded the investigation budget.")
    for name, cap in (("Daily", metrics.max_daily_cost), ("Monthly", metrics.max_monthly_cost)):
        if cap is not None:
            amount = f"{cap.normalize():f}"
            lines.append(f"{name} installation budget (UTC) · {amount} credits")
    if metrics.run_timeout_seconds is not None:
        lines.append(f"OpenRouter time limit {metrics.run_timeout_seconds} s")
    prefix = "OpenRouter · " if mixed else ""
    if metrics.max_input_bytes is not None:
        used = sum(step.input_bytes or 0 for step in cloud_steps)
        lines.append(f"{prefix}Request size {used} of {metrics.max_input_bytes} bytes")
    if metrics.max_output_tokens is not None:
        accounted = sum(step.accounted_output_tokens for step in cloud_steps)
        lines.append(f"{prefix}Output tokens including reserves {accounted} of {metrics.max_output_tokens}")
    for step in metrics.steps:
        parts = [names[step.stage], step.status, f"{step.duration_ms} ms"]
        if step.fallback_index:
            reason = {"network": "network error", "timeout": "timeout"}.get(step.fallback_trigger)
            if reason is None:
                reason = (step.fallback_trigger or "").replace("http_", "HTTP ")
            parts.append(f"Fallback model #{step.fallback_index} · {reason}")
        if step.model_provider and step.model_name:
            kind = provider_of(step)
            parts.append(f"{MODEL_PROVIDERS.get(kind, kind)} · {step.model_name}")
        if step.blocked_cost is not None:
            amount = f"{step.blocked_cost.normalize():f}"
            scope = {
                "day": "daily budget", "month": "monthly budget", "provider": "connection budget",
            }.get(step.blocked_cost_scope, "investigation budget")
            parts.append(f"{scope} · insufficient funds to reserve {amount} credits")
        if step.deadline_exceeded:
            parts.append("overall time limit reached")
        if step.limit_blocked:
            parts.append("request limit reached")
        if step.blocked_input_bytes is not None:
            parts.append(f"request size of {step.blocked_input_bytes} bytes exceeds the remaining allowance")
        if step.output_limit_blocked:
            parts.append("insufficient output tokens")
        if step.prompt_version:
            parts.append(step.prompt_version)
        if step.http_attempts:
            parts.append(f"HTTP attempts {step.http_attempts}")
            if provider_of(step) == "openrouter":
                parts.append(format_cost(step.cost, step.http_attempts))
            if step.input_bytes is not None:
                parts.append(f"{step.input_bytes} bytes")
            if step.input_tokens is None or step.output_tokens is None:
                parts.append("token usage unknown")
            else:
                parts.append(f"input tokens {step.input_tokens}, output tokens {step.output_tokens}")
        reserved = step.accounted_output_tokens - (step.output_tokens or 0)
        if reserved > 0:
            parts.append(f"unconfirmed reserve {reserved}")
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
        self.models = Models(self)
        self.address = tk.StringVar(value=os.environ.get("LOGWARDEN_API_URL", "http://127.0.0.1:8000"))
        self.notice = tk.StringVar()
        header = tk.Frame(root, bg=INK, padx=22, pady=10)
        header.pack(fill="x")
        tk.Label(header, text="LogWarden", fg="white", bg=INK,
                 font=(self.family, 15, "bold")).pack(side="left")
        self.server = ttk.Button(header, text="Sign in", command=self.logout, state="disabled")
        self.server.pack(side="right")
        self.deployment_job = None
        self.servers = ServerManager(self)
        self.notifications = NotificationCenter(self, header)
        self.content = ttk.Frame(root, padding=(24, 16))
        ttk.Label(root, textvariable=self.notice, padding=(24, 7), wraplength=660,
                  style="Muted.TLabel").pack(side="bottom", fill="x")
        self.content.pack(fill="both", expand=True)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.connection()

    def close(self):
        self.servers.disconnect()
        self.stop_installation()
        if self.timer is not None:
            self.root.after_cancel(self.timer)
        self.notifications.stop()
        self.page += 1
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.root.destroy()

    def navigation(self, section, back):
        bar = ttk.Frame(self.content)
        bar.pack(fill="x", pady=(0, 12))
        pages = [("Incidents", self.incidents)]
        if self.api.allows(Permission.SERVICE_READ):
            pages.append(("Services", self.monitoring.services))
        if self.api.allows(Permission.MODEL_PROFILE_READ):
            pages.append(("Models", self.models.profiles))
        if self.api.allows(Permission.USER_READ):
            pages.append(("Team", self.management.team))
        if self.api.allows(Permission.AUDIT_READ):
            pages.append(("Audit log", self.management.audit))
        if self.api.allows(Permission.AI_USAGE_READ):
            pages.append(("AI usage", partial(show_usage, self)))
        pages.append(("My profile", self.management.profile))
        links = []
        for label, open_page in pages:
            style = "Selected.Nav.TButton" if label == section else "Nav.TButton"
            links.append(ttk.Button(bar, text=label, style=style, command=partial(self.refresh_view, open_page)))
        if back:
            links.append(ttk.Button(bar, text="‹  Back", style="Nav.TButton", command=lambda: None if self.busy else back()))

        def layout(event):
            x = y = 0
            height = max(link.winfo_reqheight() for link in links)
            for link in links:
                width = link.winfo_reqwidth()
                if x and x + width > event.width:
                    y += height + 3
                    x = 0
                link.place(x=x, y=y, height=height)
                x += width + 2
            bar.configure(height=y + height)

        bar.bind("<Configure>", layout)
        bar.configure(height=links[0].winfo_reqheight())

    def stop_installation(self):
        if self.deployment_job is not None:
            self.deployment_job.cancel()
            self.deployment_job = None

    def screen(self, title, back=None, *, section="Incidents"):
        self.stop_installation()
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
            ttk.Button(self.content, text="‹  Back", command=back).pack(anchor="w", pady=(0, 7))
        ttk.Label(self.content, text=title, style="Title.TLabel").pack(anchor="w", pady=(0, 10))

    def request(self, work, done):
        if self.busy:
            return
        self.busy = True
        self.notice.set("Contacting server…")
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
        self.screen("Sign out of LogWarden")
        self.server.configure(state="disabled")

        def disconnect():
            try:
                api.logout()
            except ApiError:
                return "Signed out locally. The server did not confirm that the session ended."
            return ""

        self.request(disconnect, self.connection)

    def connected(self, api):
        self.api = api
        self.notifications.start()
        self.show_profile(api.profile)
        self.incident_offset = 0
        self.incidents()

    def connection(self, message=""):
        self.servers.disconnect()
        self.notifications.stop()
        self.api = None
        self.server.configure(text="Sign in", state="disabled")
        self.screen("Sign in to LogWarden")
        self.notice.set(message)
        ttk.Label(self.content, text="Server URL").pack(anchor="w", pady=(8, 3))
        field = ttk.Entry(self.content, textvariable=self.address, width=58)
        field.pack(anchor="w", ipady=3)
        username = self.entry("Username")
        password = self.entry("Password")
        password.configure(show="•")
        username.focus_set()

        def connect(event=None):
            if self.busy:
                return
            name, secret = username.get().strip(), password.get()
            if not name or not secret:
                self.notice.set("Enter your username and password.")
                return
            try:
                candidate = DesktopApi(self.address.get())
            except ApiError as exc:
                self.notice.set(str(exc))
                return
            password.delete(0, "end")

            def authenticate():
                candidate.check()
                candidate.login(name, secret)
                return candidate

            self.request(authenticate, self.connected)

        field.bind("<Return>", lambda _: username.focus_set())
        username.bind("<Return>", lambda _: password.focus_set())
        password.bind("<Return>", connect)

        def install():
            from logwarden.desktop.deployment import show_installation

            show_installation(self)

        actions = ttk.Frame(self.content)
        actions.pack(anchor="w", pady=(12, 0))
        self.button("Sign in", connect, actions, primary=True)
        self.button("My servers", lambda: None if self.busy else self.servers.show(), actions)
        self.button("Install on server", install, actions)

    def show_profile(self, profile):
        name = profile.username if len(profile.username) <= 28 else profile.username[:27] + "…"
        self.server.configure(text=f"{name} · {profile.role.value} · Sign out", state="normal")

    def refresh_view(self, redraw):
        def refreshed(profile):
            self.show_profile(profile)
            redraw()

        self.request(self.api.refresh_profile, refreshed)

    def pager(self, items, offset, navigate, open_selected, label="Open"):
        bar = ttk.Frame(self.content)
        bar.pack(fill="x")
        if items and open_selected:
            self.button(label, open_selected, bar, primary=True)
        if offset:
            self.button("Previous", lambda: navigate(max(0, offset - PAGE_SIZE)), bar)
        if len(items) > PAGE_SIZE:
            self.button("Next", lambda: navigate(offset + PAGE_SIZE), bar)
        if items:
            ttk.Label(bar, text=f"{offset + 1}–{offset + min(PAGE_SIZE, len(items))}",
                      style="Muted.TLabel").pack(side="right")

    def incidents(self, offset=None):
        if offset is not None:
            self.incident_offset = offset
        offset = self.incident_offset
        self.screen("Incidents")
        bar = ttk.Frame(self.content)
        bar.pack(fill="x")
        if self.api.allows(Permission.INCIDENT_CREATE):
            self.button("New incident", self.new_incident, bar, primary=True)
        self.button("Refresh", partial(self.refresh_view, self.incidents), bar)

        def loaded(items):
            if not items:
                ttk.Label(self.content, text="No incidents on this page.").pack(anchor="w", pady=12)
            rows = [
                (i.service_name, i.error_code if i.error_code is not None else "—", i.description, local_time(i.created_at))
                for i in items[:PAGE_SIZE]
            ]
            action = table(self.content, [("Service", 150), ("HTTP", 68), ("Description", 350), ("Created", 145)],
                           rows, lambda n: self.incident(items[n]))
            self.pager(items, offset, self.incidents, action)

        self.request(partial(self.api.incidents, offset), loaded)

    def new_incident(self):
        self.screen("New incident", self.incidents)
        name = self.entry("Service")
        code = self.entry("HTTP status", "500")
        description = self.entry("Description")

        def save():
            try:
                data = IncidentCreate(service_name=name.get(), error_code=code.get(), description=description.get())
            except ValidationError:
                self.notice.set("Enter a service name (up to 100 characters), description (up to 2,000), and status code from 400 to 599.")
                return
            self.request(partial(self.api.create_incident, data), self.incident)

        self.button("Create incident", save, primary=True)

    def incident(self, incident, offset=0, *, parent=None):
        self.screen(incident.service_name, parent or self.incidents)
        label = f"HTTP {incident.error_code}" if incident.error_code is not None else "No HTTP status"
        ttk.Label(self.content, text=f"{label}   ·   {local_time(incident.created_at)}",
                  style="Muted.TLabel").pack(anchor="w")
        description = tk.Text(self.content, height=3, wrap="word", borderwidth=0,
                              background=PAPER, foreground=INK, font=(self.family, 10))
        description.insert("1.0", incident.description)
        description.configure(state="disabled")
        description.pack(fill="x", pady=(4, 10))
        ttk.Label(self.content, text="Investigations", style="Heading.TLabel").pack(anchor="w")
        back = partial(self.incident, incident, offset, parent=parent)
        bar = ttk.Frame(self.content)
        bar.pack(fill="x", pady=(8, 0))
        if self.api.allows(Permission.INVESTIGATION_CREATE):
            self.button("New investigation", lambda: self.new_run(incident, back), bar, primary=True)
        self.button("Refresh", partial(self.refresh_view, back), bar)

        def loaded(items):
            if not items:
                ttk.Label(self.content, text="No investigations on this page.").pack(anchor="w", pady=8)
            rows = [(local_time(r.created_at), run_status(r), r.model_provider, r.model_name)
                    for r in items[:PAGE_SIZE]]
            can_open = self.api.allows(Permission.INVESTIGATION_READ)
            action = table(self.content, [("Created", 145), ("Status", 160), ("Provider", 120), ("Model", 250)],
                           rows, (lambda n: self.run(items[n].id, back)) if can_open else None)
            self.pager(items, offset, partial(self.incident, incident, parent=parent), action if can_open else None)

        self.request(partial(self.api.runs, incident.id, offset), loaded)

    def new_run(self, incident, back):
        show_run_form(self, incident.id, back, service_name=incident.service_name)

    def run(self, run_id, back, detail=None):
        reload = partial(self.run, run_id, back)
        self.screen("Investigation", back)
        bar = ttk.Frame(self.content)
        bar.pack(fill="x")
        self.button("Refresh", reload, bar)

        def loaded(run):
            mode = f"{run.model_provider} / {run.model_name}"
            if run.result and run.result.fallback_reason:
                mode = "Local report instead of OpenRouter"
            if run.local_only:
                mode += " · Local only"
            ttk.Label(self.content, text=f"{run_status(run)}   ·   {mode}", wraplength=645,
                      style="Heading.TLabel").pack(anchor="w", pady=(10, 2))
            if run.status == "pending" and run.queued_at is None:
                self.button("Start", lambda: self.request(partial(self.api.start, run.id), lambda _: reload()),
                            bar, primary=True)
                if self.api.allows(Permission.INVESTIGATION_UPDATE):
                    self.button("Model settings", partial(show_run_form, self, run.incident_id, back, run=run), bar)
            elif run.status in {"pending", "running"}:
                self.notice.set("Status updates automatically.")
                def poll():
                    self.timer = None
                    def refreshed(current):
                        if current == run:
                            self.notice.set("Status updates automatically.")
                            self.timer = self.root.after(2000, poll)
                        else:
                            self.run(run_id, back, current)
                    self.request(partial(self.api.detail, run_id), refreshed)
                self.timer = self.root.after(2000, poll)

            if run.result is not None or run.status in {"completed", "failed"}:
                self.button("View snapshot", lambda: self.evidence(run.id, reload), bar)
            report = run.exportable_report
            if report is not None:
                self.button("Save Markdown", partial(self.save_report, report, ReportFormat.MARKDOWN), bar)
                self.button("Save JSON", partial(self.save_report, report, ReportFormat.JSON), bar)
            text = text_panel(self.content, self.family)
            self.render_result(text, run, lambda n: self.evidence(run.id, reload, n))

        if detail is None:
            self.request(partial(self.api.detail, run_id), loaded)
        else:
            loaded(detail)

    def save_report(self, report: Report, file_format: ReportFormat):
        filename = filedialog.asksaveasfilename(
            parent=self.root, title="Save report", confirmoverwrite=True,
            initialfile=file_format.filename(report.context.investigation_id),
            defaultextension=file_format.extension,
            filetypes=[(file_format.name, "*" + file_format.extension)],
        )
        if not filename:
            return
        target = Path(filename)
        if target.suffix.lower() != file_format.extension:
            self.notice.set(f"Choose a file with the {file_format.extension} extension.")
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
            self.notice.set("Could not save the report. Check file permissions and available disk space.")
            return
        self.notice.set(f"Report saved · {target.name}")

    def render_result(self, text, run, show_line):
        def link(n):
            tag = f"line-{n}"
            text.insert("end", f"Line {n}", ("reference", tag))
            text.tag_bind(tag, "<Button-1>", lambda event: show_line(n))

        def show_code(ref):
            code = result.code_context
            if result.verified_code_evidence is not None:
                row = verified.get(ref)
                if row is None:
                    text.insert("end", "Source reference unavailable\n")
                    return
                location = code.locations[row.snippet_id - 1]
                text.insert("end", f"{row.path}:{row.line_number}  Verified source reference\n")
                text.insert("end", f"Commit {row.commit_sha}  Deployed {local_time(code.deployed_at)}\n")
                text.insert("end", f"Stack frame at line {location.line_number}")
                if location.changed_in_deployment is not None:
                    change = "Changed" if location.changed_in_deployment else "Unchanged"
                    text.insert("end", f"  {change} in this deployment")
                text.insert("end", "\nLinked log lines  ")
                for number in dict.fromkeys(location.log_line_numbers):
                    link(number)
                    text.insert("end", "  ")
                text.insert("end", "\n")
                return

            parts = ref.split(":")
            if code and len(parts) == 4 and parts[1] == code.commit_sha and parts[2].isdecimal() and parts[3].isdecimal():
                index, line = int(parts[2]), int(parts[3])
                if 1 <= index <= len(code.locations):
                    location = code.locations[index - 1]
                    if location.start_line <= line <= location.end_line:
                        text.insert("end", f"{location.path}:{line}  {code.commit_sha[:10]}\n")
                        return
            text.insert("end", "Source reference unavailable\n")

        def show_reference(ref):
            if ref in commits:
                commit = commits[ref]
                text.insert("end", f"{commit.commit_sha[:12]}  {commit.summary}\n")
            elif ref in requests:
                row = requests[ref]
                if row.line_number is not None:
                    link(row.line_number)
                text.insert("end", f"   {row.method} {row.route}   HTTP {row.status_code}\n")
            elif ref.startswith("code:"):
                show_code(ref)
            elif ref in lines:
                link(lines[ref])
                text.insert("end", "\n")

        def show_analysis(source, analysis, steps=()):
            titles = {
                "completed": f"{source} analysis",
                "skipped": f"{source} analysis skipped",
                "failed": f"{source} analysis failed",
            }
            text.insert("end", titles[analysis.status] + "\n", "heading")
            text.insert("end", analysis.summary + "\n")
            for finding in analysis.findings:
                text.insert("end", finding.explanation + "\n", "heading")
                text.insert("end", f"Confidence: {finding.confidence}\n")
                for ref in finding.evidence_ids:
                    show_reference(ref)
            for step in steps:
                text.insert("end", f"• {step}\n")

        def show_final_report(report):
            names = {"investigator": "Root cause", "log": "Log", "git": "Git", "api": "API", "code": "Code"}
            context = report.context
            text.insert("end", f"Investigation summary · {context.service_name}\n", "heading")
            text.insert("end", f"{local_time(context.window_start)} — {local_time(context.window_end)}\n")
            if report.assessment == "insufficient_evidence":
                text.insert("end", "Insufficient evidence to suggest a cause.\n")
            for index, section in enumerate(report.sections):
                show_analysis(names[section.source], section)
                if index == 0 and report.next_steps:
                    text.insert("end", "Next steps\n", "heading")
                    for step in report.next_steps:
                        text.insert("end", f"• {step}\n")

        def show_legacy_report(result):
            if result.root_cause_analysis:
                show_analysis("Root cause", result.root_cause_analysis, result.root_cause_analysis.next_steps)
            if result.report:
                report = result.report
                title = "Insufficient evidence" if report.assessment == "insufficient_evidence" else "AI report"
                text.insert("end", title + "\n", "heading")
                text.insert("end", report.summary + "\n")
                for hypothesis in report.hypotheses:
                    text.insert("end", hypothesis.explanation + "\n", "heading")
                    text.insert("end", f"Confidence: {hypothesis.confidence}   ")
                    for n in hypothesis.line_numbers:
                        link(n)
                        text.insert("end", "   ")
                    text.insert("end", "\n")
                text.insert("end", "Next steps\n", "heading")
                for step in report.next_steps:
                    text.insert("end", f"• {step}\n")
            if result.git_analysis:
                show_analysis("Git", result.git_analysis, result.git_analysis.next_steps)
            if result.api_analysis:
                show_analysis("API", result.api_analysis, result.api_analysis.next_steps)
            if result.code_analysis:
                show_analysis("Code", result.code_analysis, result.code_analysis.next_steps)

        if run.error_message:
            text.insert("end", run.error_message + "\n")
        result = run.result
        if result is not None:
            verified = {}
            if result.verified_code_evidence and run.exportable_report is not None:
                verified = {row.reference: row for row in result.verified_code_evidence}
            commits = {item.reference: item for item in result.git.commits} if result.git else {}
            requests = {row.reference: row for row in result.api_errors}
            lines = {f"log:{n}": n for n in result.report.analyzed_line_numbers} if result.report else {}
            if result.final_report:
                show_final_report(result.final_report)
            else:
                show_legacy_report(result)
            if result.agent_metrics:
                text.insert("end", "Agent activity\n", "heading")
                text.insert("end", format_agent_metrics(result.agent_metrics, run.model_provider))
            if result.api_errors:
                text.insert("end", "HTTP errors by route in the snapshot\n", "heading")
                for group in group_api_errors(result.api_errors):
                    first = group[0]
                    text.insert("end", f"{first.method} {first.route}   HTTP {first.status_code}   × {len(group)}   ")
                    if first.line_number is not None:
                        link(first.line_number)
                    text.insert("end", "\n")
            text.insert("end", f"Errors in snapshot: {len(result.errors)}\n", "heading")
            text.insert("end", f"Lines analyzed: {result.analyzed_lines}\n")
            for error in result.errors:
                link(error.line_number)
                text.insert("end", f"   {error.level}   {error.message}\n")
        text.configure(state="disabled")

    def evidence(self, run_id, back, line=None):
        self.screen("Log snapshot", back)
        self.button("Refresh", lambda: self.evidence(run_id, back, line))

        def loaded(snapshot):
            ttk.Label(self.content, text=f"{snapshot.source_path}   ·   {len(snapshot.lines)} of {snapshot.matched_count}",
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
                text.insert("end", "This snapshot is empty.")
            text.configure(state="disabled")
            if target:
                text.see(target)
            elif line is not None:
                self.notice.set(f"Line {line} is missing from this snapshot.")

        self.request(partial(self.api.evidence, run_id), loaded)


def main():
    root = tk.Tk()
    Desktop(root)
    root.mainloop()
