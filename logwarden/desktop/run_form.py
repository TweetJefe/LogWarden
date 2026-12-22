import tkinter as tk
from functools import partial
from tkinter import ttk

from pydantic import ValidationError

from logwarden.auth.permissions import Permission
from logwarden.desktop.models import actions, hint, profile_label, tab
from logwarden.desktop.usage_view import AGENTS
from logwarden.desktop.widgets import PROVIDERS, field
from logwarden.investigations.schemas import InvestigationCreate, InvestigationUpdate


def run_changes(run, data):
    changes = {}
    if data.model_profile_id is not None:
        if data.model_profile_id != run.model_profile_id:
            changes["model_profile_id"] = data.model_profile_id
    elif run.model_profile_id or (run.model_provider, run.model_name) != (data.model_provider, data.model_name):
        changes.update(model_provider=data.model_provider, model_name=data.model_name)
    for attr in ("agent_profile_ids", "fallback_profile_ids", "local_only"):
        if getattr(run, attr) != getattr(data, attr):
            changes[attr] = getattr(data, attr)
    return InvestigationUpdate(**changes) if changes else None


def show_run_form(ui, incident_id, back, *, service_name="", run=None):
    cancel = partial(ui.run, run.id, back) if run else back
    ui.screen("Investigation settings" if run else "New investigation", cancel)
    if service_name:
        ttk.Label(ui.content, text=service_name, style="Muted.TLabel").pack(anchor="w", pady=(0, 5))
    bar = actions(ui)
    book = ttk.Notebook(ui.content)
    book.pack(fill="both", expand=True)
    main = tab(book, "Primary model")
    mode = tk.StringVar(master=main, value="local")
    local = tk.BooleanVar(master=main, value=bool(run and run.local_only))
    labels = {"local": "Local analysis without AI", **PROVIDERS}
    has_profiles = getattr(ui.api, "profile", None) is not None and ui.api.allows(Permission.MODEL_PROFILE_READ)
    if has_profiles:
        labels["profile"] = "Saved profile"
    for i, (value, label) in enumerate(labels.items()):
        button = ttk.Radiobutton(main, text=label, variable=mode, value=value)
        button.grid(row=i // 2, column=i % 2, sticky="w", padx=(0, 14), pady=2)
    model = field(main, "Model ID", "")
    selectors = {}
    options = []
    profiles = {}

    def selector(page, name, title, first, selected):
        widget = field(page, title, first, [first])
        selectors[name] = (widget, first, selected)
        return widget

    if has_profiles:
        primary = selector(main, "profile", "Profile", "Select a profile", run.model_profile_id if run else None)
        agents = tab(book, "Agents")
        for stage, name in AGENTS.items():
            selector(agents, stage, name, "Primary model", run.agent_profile_ids.get(stage) if run else None)
        hint(agents, "A profile overrides the primary model for this agent only. The server determines which agents run.")
        reserve = tab(book, "Fallback")
        previous = run.fallback_profile_ids if run else []
        for i in range(3):
            selector(reserve, i, f"Fallback {i + 1}", "None selected", previous[i] if i < len(previous) else None)
        hint(reserve, "Profiles are tried in order. If a request fails, any agent may send the prepared data "
                      "to the next model. Use only trusted connections.")

    help_text = ttk.Label(main, wraplength=585, style="Muted.TLabel")
    help_text.grid(row=main.grid_size()[1], column=0, columnspan=2, sticky="w", pady=(8, 0))

    previous_mode = None

    def sync(*_):
        nonlocal previous_mode
        if mode.get() == previous_mode:
            return
        previous_mode = mode.get()
        manual = mode.get() in PROVIDERS
        model.configure(state="normal")
        model.delete(0, "end")
        if not manual:
            model.configure(state="disabled")
        if has_profiles:
            primary.configure(state="readonly" if mode.get() == "profile" else "disabled")
            for page in (agents, reserve):
                book.tab(page, state="disabled" if mode.get() == "local" else "normal")
        ui.notice.set("")
        if mode.get() == "local":
            help_text.configure(text="Errors are collected from logs without calling a model. Agent assignments and fallbacks are ignored.")
        else:
            help_text.configure(text="Agents may send log excerpts, commit details, and HTTP request data to models. "
                                "You cannot turn off “Local models only” after saving.")

    def load(items):
        available = [p for p in items if p.is_enabled and p.provider_enabled]
        profiles.update({p.id: p for p in available})
        options.extend(profiles)
        for widget, first, selected in selectors.values():
            values = [first, *(profile_label(p) for p in available)]
            if selected and selected not in profiles:
                values.append("Unavailable · replace profile")
            widget.configure(values=values)
            widget.current(options.index(selected) + 1 if selected in profiles else len(values) - 1 if selected else 0)
        if not available:
            ui.notice.set("No profiles available. Enter a model manually.")
        elif run and run.model_profile_id:
            ui.notice.set(f"This investigation uses {run.model_provider} / {run.model_name}. "
                          "The list shows current profile settings.")

    def selection(name):
        index = selectors[name][0].current()
        if not 0 <= index <= len(options):
            raise ValueError("Replace the unavailable profile or remove it from the settings.")
        return options[index - 1] if index else None

    def build():
        provider = mode.get()
        args = {"incident_id": incident_id, "local_only": local.get()}
        if provider == "local":
            return InvestigationCreate(**args, model_provider="local", model_name="log-errors")
        if provider == "profile":
            args["model_profile_id"] = selection("profile")
            if not args["model_profile_id"]:
                raise ValueError("Select a primary profile.")
        else:
            if not model.get().strip():
                raise ValueError(f"Enter a model ID ({PROVIDERS.get(provider, provider)}).")
            args.update(model_provider=provider, model_name=model.get().strip())
        if has_profiles:
            overrides = {stage: value for stage in AGENTS if (value := selection(stage))}
            backups = [value for i in range(3) if (value := selection(i))]
            used = set(overrides.values()) | {args.get("model_profile_id")}
            if len(set(backups)) != len(backups) or used.intersection(backups):
                raise ValueError("Fallback profiles must be distinct from each other and from the primary profiles.")
            if local.get() and any(profiles[key].provider_type == "openrouter" for key in used.union(backups) if key):
                raise ValueError("OpenRouter profiles are unavailable in local mode.")
            args.update(agent_profile_ids=overrides, fallback_profile_ids=backups)
        if local.get() and provider == "openrouter":
            raise ValueError("For local mode, select Ollama or a local OpenAI-compatible server.")
        return InvestigationCreate(**args)

    def save():
        if ui.busy:
            return
        try:
            data = build()
            if run:
                patch = run_changes(run, data)
                if patch is None:
                    ui.notice.set("No changes to save.")
                    return
                work = partial(ui.api.update_run, run.id, patch)
            else:
                work = partial(ui.api.create_run, data)
        except ValidationError:
            ui.notice.set("Check the selected profiles and model ID.")
            return
        except ValueError as exc:
            ui.notice.set(str(exc))
            return
        ui.request(work, lambda saved: ui.run(saved.id, back))

    submit = ui.button("Save" if run else "Create investigation", save, bar, primary=True)
    toggle = ttk.Checkbutton(bar, text="Local models only", variable=local)
    toggle.pack(side="left", padx=10)
    if run and run.local_only:
        toggle.state(["disabled"])
    mode.trace_add("write", sync)
    initial = run.model_provider.casefold().replace("_", "-") if run else "local"
    mode.set("profile" if run and run.model_profile_id else initial)
    if run and mode.get() in PROVIDERS:
        model.insert(0, run.model_name)
    if has_profiles:
        if run:
            submit.state(["disabled"])

        def loaded(items):
            load(items)
            submit.state(["!disabled"])

        ui.request(ui.api.model_profiles, loaded)
