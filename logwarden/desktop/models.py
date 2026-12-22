from functools import partial
from tkinter import ttk

from pydantic import ValidationError

from logwarden.auth.permissions import Permission
from logwarden.desktop.management import confirm
from logwarden.desktop.usage_view import show_usage
from logwarden.desktop.widgets import PROVIDERS, field, flag, table
from logwarden.model_profiles.schemas import ProfileCreate, ProfileUpdate
from logwarden.providers.schemas import ProviderCreate, ProviderUpdate

SECTION = "Models"
LIMITS = {
    "max_http_attempts_per_run": "HTTP attempts",
    "max_input_bytes_per_run": "Input bytes",
    "max_output_tokens_per_run": "Output tokens",
    "max_cost_per_run": "OpenRouter credits",
}
STATUS = {
    "ok": "Connected",
    "disabled": "Connection disabled",
    "missing_key": "API key required",
    "invalid_key": "Server rejected the API key",
    "forbidden": "Access denied by server",
    "insufficient_credits": "Insufficient credits",
    "endpoint_not_found": "Check the base URL",
    "rate_limited": "Too many requests. Try again later",
    "timeout": "Server timed out",
    "unreachable": "Server unavailable",
    "invalid_response": "Could not read the server response",
    "provider_error": "Provider error",
}


def check_message(result):
    latency = f" · {result.latency_ms} ms" if result.latency_ms is not None else ""
    return STATUS[result.status] + latency


def profile_label(profile):
    return f"{profile.name}  ·  {PROVIDERS[profile.provider_type]}  ·  {profile.model_name}"


def tab(book, title):
    page = ttk.Frame(book, padding=12)
    page.columnconfigure(1, weight=1)
    book.add(page, text=title)
    return page


def hint(page, text):
    ttk.Label(page, text=text, style="Muted.TLabel", wraplength=565).grid(
        row=page.grid_size()[1], column=0, columnspan=2, sticky="w", pady=6,
    )


def actions(ui):
    bar = ttk.Frame(ui.content)
    bar.pack(side="bottom", fill="x", pady=(8, 0))
    return bar


def changes(data, row):
    return {key: value for key, value in data.model_dump().items() if value != getattr(row, key)}


def optional_number(widget, convert=int):
    value = widget.get().strip()
    return convert(value.replace(",", ".")) if value else None


class Models:
    def __init__(self, desktop):
        self.ui = desktop

    def profiles(self):
        ui = self.ui
        if not ui.api.allows(Permission.MODEL_PROFILE_READ):
            return ui.incidents()
        ui.screen("Model profiles", section=SECTION)
        bar = ttk.Frame(ui.content)
        bar.pack(fill="x")
        admin = ui.api.allows(Permission.MODEL_PROFILE_MANAGE)
        if admin:
            ui.button("New profile", self.new_profile, bar, primary=True)
        if ui.api.allows(Permission.PROVIDER_MANAGE):
            ui.button("Connections", self.providers, bar)
        ui.button("Refresh", self.profiles, bar)

        def loaded(profiles):
            if not profiles:
                text = "Add a connection, then create a profile." if admin else "No profiles yet."
                ttk.Label(ui.content, text=text, style="Muted.TLabel").pack(anchor="w", pady=14)
                return
            rows = [
                (p.name, PROVIDERS[p.provider_type], p.model_name, p.max_output_tokens or "—",
                 "Available" if p.is_enabled and p.provider_enabled else "Disabled")
                for p in profiles
            ]
            columns = [("Profile", 152), ("Provider", 145), ("Model", 195), ("Tokens", 78), ("Status", 100)]
            open_row = table(ui.content, columns, rows, lambda n: self.profile(profiles[n]))
            ui.button("Open profile", open_row, actions(ui))

        ui.request(ui.api.model_profiles, loaded)

    def providers(self):
        ui = self.ui
        if not ui.api.allows(Permission.PROVIDER_MANAGE):
            return ui.incidents()
        ui.screen("Connections", self.profiles, section=SECTION)
        bar = ttk.Frame(ui.content)
        bar.pack(fill="x")
        ui.button("Add connection", self.provider, bar, primary=True)
        ui.button("Refresh", self.providers, bar)

        def loaded(items):
            if not items:
                ttk.Label(ui.content, text="No saved connections yet.", style="Muted.TLabel").pack(
                    anchor="w", pady=14,
                )
                return
            rows = [
                (p.name, PROVIDERS[p.provider_type], "Enabled" if p.is_enabled else "Disabled",
                 "Yes" if p.is_default else "—", "Saved" if p.has_api_key else "—") for p in items
            ]
            columns = [("Name", 175), ("Provider", 150), ("Status", 104), ("Default", 128), ("Key", 92)]
            open_row = table(ui.content, columns, rows, lambda n: self.provider(items[n]))
            ui.button("Open connection", open_row, actions(ui), primary=True)
            ui.notice.set("Open a connection to test it or manage keys and budgets.")

        ui.request(ui.api.providers, loaded)

    def provider(self, item=None):
        ui = self.ui
        if not ui.api.allows(Permission.PROVIDER_MANAGE):
            return ui.incidents()
        ui.screen("Connection" if item else "New connection", self.providers, section=SECTION)
        bar = actions(ui)
        book = ttk.Notebook(ui.content)
        book.pack(fill="both", expand=True)
        main = tab(book, "Settings")
        access = tab(book, "API key")
        budget = tab(book, "Per-run limits")
        name = field(main, "Name", item.name if item else "")
        kind = field(main, "Provider", PROVIDERS[item.provider_type] if item else "OpenRouter", list(PROVIDERS.values()))
        url = field(main, "Base URL", (item.base_url or "") if item else "")
        output = field(main, "Response format", (item.output_mode or "native") if item else "native",
                       ["native", "tool", "prompted"])
        enabled = flag(main, "Enable connection", item.is_enabled if item else True)
        default = flag(main, "Use as the default for this provider", item.is_default if item else False)
        hint(main, "The LogWarden server connects to this URL. OpenRouter uses a fixed URL.")
        stored = bool(item and item.has_api_key)
        key = field(access, "New key" if stored else "API key", "")
        key.configure(show="•", exportselection=False)
        clear = flag(access, "Remove saved key", False) if stored else None
        hint(access, "A key is stored on the server. Leave this field blank to keep it." if stored else
             "No saved key. If left blank, the server may use a key from its environment.")
        hint(access, "Replace or remove the saved key when changing the URL or provider type.")
        limits = {}
        for attr, title in LIMITS.items():
            value = getattr(item, attr, None)
            limits[attr] = field(budget, title, "" if value is None else str(value))
        hint(budget, "Leave a field blank to remove its connection limit. All agents on this connection share these limits. "
                     "Server limits still apply. Zero credits prevents reservations for paid requests.")

        def provider_type():
            return next(code for code, label in PROVIDERS.items() if label == kind.get())

        def sync(event=None):
            code = provider_type()
            url.configure(state="disabled" if code == "openrouter" else "normal")
            output.configure(state="readonly" if code == "openai-compatible" else "disabled")
            limits["max_cost_per_run"].configure(state="normal" if code == "openrouter" else "disabled")

        kind.bind("<<ComboboxSelected>>", sync)
        sync()

        def save():
            if ui.busy:
                return
            code = provider_type()
            secret = key.get().strip()
            remove = bool(clear and clear.get())
            if (secret and remove) or (secret and (not secret.isascii() or not secret.isprintable() or len(secret) > 4096)):
                book.select(access)
                ui.notice.set("Enter a valid key or choose to remove the saved key.")
                return
            fields = {}
            if secret or remove:
                fields["api_key"] = secret or None
            try:
                values = {attr: optional_number(box) for attr, box in limits.items() if attr != "max_cost_per_run"}
                cost = limits["max_cost_per_run"].get().strip().replace(",", ".")
                values["max_cost_per_run"] = (cost or None) if code == "openrouter" else None
                data = ProviderCreate(
                    name=name.get(), provider_type=code, base_url=url.get().strip() if code != "openrouter" else None,
                    output_mode=output.get() if code == "openai-compatible" else None,
                    is_enabled=enabled.get(), is_default=default.get(), **values, **fields,
                )
            except ValidationError as exc:
                location = exc.errors(include_input=False)[0]["loc"]
                attr = location[0] if location else None
                if attr in LIMITS:
                    book.select(budget)
                    ui.notice.set(f"{LIMITS[attr]} · Check the limit. Use a positive whole number, or a nonnegative amount for credits.")
                else:
                    book.select(main)
                    ui.notice.set("Check the connection name and base URL.")
                return
            except ValueError:
                book.select(budget)
                ui.notice.set("Requests, bytes, and tokens must be whole numbers.")
                return
            if item:
                patch = changes(data, item) | fields
                if "provider_type" in patch and data.is_default:
                    patch["is_default"] = True
                if not patch:
                    ui.notice.set("No changes to save.")
                    return
                if stored and not fields and {"provider_type", "base_url"} & patch.keys():
                    book.select(access)
                    ui.notice.set("Replace or remove the key before changing the URL or provider.")
                    return
                if remove and not confirm(ui, "Remove key?", "The saved key will be removed from the server."):
                    return
                work = partial(ui.api.update_provider, item.id, ProviderUpdate(**patch))
            else:
                work = partial(ui.api.create_provider, data)
            key.delete(0, "end")
            ui.request(work, self.provider)

        ui.button("Save", save, bar, primary=True)
        if item:
            def delete():
                if confirm(ui, "Delete connection?", f"Delete “{item.name}” and its key? If this is the default connection, "
                           "the server will revert to its environment settings."):
                    ui.request(partial(ui.api.delete_provider, item.id), lambda _: self.providers())

            def test():
                ui.request(partial(ui.api.test_provider, item.id), lambda result: ui.notice.set(check_message(result)))

            ui.button("Test", test, bar)
            ui.button("New profile", partial(self.new_profile, item.id), bar)
            ui.button("Usage", partial(show_usage, ui, connection=item), bar)
            ui.button("Delete", delete, bar).configure(style="Danger.TButton")
            ui.notice.set("The test uses the saved settings.")

    def new_profile(self, provider_id=None):
        self.profile(None, provider_id)

    def profile(self, item, provider_id=None):
        ui = self.ui
        if not ui.api.allows(Permission.MODEL_PROFILE_READ):
            return ui.incidents()
        ui.screen("Model profile" if item else "New profile", self.profiles, section=SECTION)
        if not ui.api.allows(Permission.MODEL_PROFILE_MANAGE):
            if item:
                for label, value in (
                    ("Name", item.name), ("Provider", PROVIDERS[item.provider_type]), ("Model", item.model_name),
                    ("Temperature", item.temperature if item.temperature is not None else "Default"),
                    ("Token limit", item.max_output_tokens or "Default"),
                    ("Agent timeout (seconds)", item.timeout_seconds or "Server default"),
                    ("Availability", "Available" if item.is_enabled and item.provider_enabled else "Disabled"),
                ):
                    ttk.Label(ui.content, text=f"{label}    {value}", wraplength=630).pack(anchor="w", pady=4)
            return
        ui.request(ui.api.providers, partial(self.profile_form, item, provider_id))

    def profile_form(self, item, provider_id, providers):
        ui = self.ui
        if not providers:
            ui.notice.set("Add a provider connection first.")
            ui.button("Add connection", self.provider, primary=True)
            return
        bar = actions(ui)
        form = ttk.Frame(ui.content)
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)
        name = field(form, "Name", item.name if item else "")
        labels = [f"{p.name} · {PROVIDERS[p.provider_type]}" + ("" if p.is_enabled else " · disabled") for p in providers]
        selected = item.provider_id if item else provider_id
        index = next((i for i, provider in enumerate(providers) if provider.id == selected), 0)
        if selected and providers[index].id != selected:
            ui.notice.set("Connection no longer available. Refresh the list.")
            return
        provider = field(form, "Connection", labels[index], labels)
        model = ttk.Combobox(form)
        model.grid(row=2, column=1, sticky="ew", pady=2)
        ttk.Label(form, text="Model").grid(row=2, column=0, sticky="w")
        model.set(item.model_name if item else "")
        temp = field(form, "Temperature", item.temperature if item and item.temperature is not None else "")
        limit = field(form, "Output tokens", item.max_output_tokens if item and item.max_output_tokens else "")
        timeout = field(form, "Agent timeout (seconds)", item.timeout_seconds if item and item.timeout_seconds else "")
        enabled = flag(form, "Enable profile", item.is_enabled if item else True)
        hint(form, "Enter a model manually or load the catalog. Set the temperature between 0 and 2. "
                   "Timeout includes retries. Leave optional fields blank for server defaults.")

        def reset(event):
            model.configure(values=())
            model.set("")
            ui.notice.set("")

        provider.bind("<<ComboboxSelected>>", reset)

        def catalog():
            chosen = providers[provider.current()]

            def loaded(result):
                if chosen.id != providers[provider.current()].id:
                    return
                model.configure(values=[m.id for m in result.models])
                if result.status != "ok":
                    ui.notice.set(check_message(result))
                elif not result.models:
                    ui.notice.set("The catalog is empty. Enter a model manually.")
                else:
                    ui.notice.set(f"Models in catalog: {len(result.models)}. Select one from the list.")
                    model.focus_set()

            ui.request(partial(ui.api.provider_models, chosen.id), loaded)

        def save():
            try:
                data = ProfileCreate(
                    name=name.get(), provider_id=providers[provider.current()].id, model_name=model.get(),
                    temperature=optional_number(temp, float), max_output_tokens=optional_number(limit),
                    timeout_seconds=optional_number(timeout),
                    is_enabled=enabled.get(),
                )
            except ValueError:
                ui.notice.set("Check the name and model, temperature (0 to 2), token limit and timeout (1 to 3600 seconds).")
                return
            if item:
                patch = changes(data, item)
                if not patch:
                    ui.notice.set("No changes to save.")
                    return
                work = partial(ui.api.update_model_profile, item.id, ProfileUpdate(**patch))
            else:
                work = partial(ui.api.create_model_profile, data)
            ui.request(work, lambda _: self.profiles())

        ui.button("Save", save, bar, primary=True)
        ui.button("Load catalog", catalog, bar)
        if item:
            def delete():
                if confirm(ui, "Delete profile?", f"Delete the profile “{item.name}”?"):
                    ui.request(partial(ui.api.delete_model_profile, item.id), lambda _: self.profiles())

            ui.button("Delete", delete, bar).configure(style="Danger.TButton")
