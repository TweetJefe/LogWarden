from functools import partial
from tkinter import ttk

from pydantic import ValidationError

from logwarden.auth.permissions import Permission
from logwarden.desktop.management import confirm
from logwarden.desktop.usage_view import show_usage
from logwarden.desktop.widgets import PROVIDERS, field, flag, table
from logwarden.model_profiles.schemas import ProfileCreate, ProfileUpdate
from logwarden.providers.schemas import ProviderCreate, ProviderUpdate

SECTION = "Модели"
LIMITS = {
    "max_http_attempts_per_run": "HTTP-попытки",
    "max_input_bytes_per_run": "Входные данные, байт",
    "max_output_tokens_per_run": "Выходные токены",
    "max_cost_per_run": "Кредиты OpenRouter",
}
STATUS = {
    "ok": "Подключение доступно",
    "disabled": "Подключение отключено",
    "missing_key": "Требуется ключ API",
    "invalid_key": "Сервер отклонил ключ API",
    "forbidden": "Сервер запретил доступ",
    "insufficient_credits": "Недостаточно средств",
    "endpoint_not_found": "Проверьте базовый URL",
    "rate_limited": "Слишком много запросов. Повторите позже",
    "timeout": "Сервер не ответил вовремя",
    "unreachable": "Сервер недоступен",
    "invalid_response": "Не удалось прочитать ответ сервера",
    "provider_error": "Ошибка провайдера",
}


def check_message(result):
    latency = f" · {result.latency_ms} мс" if result.latency_ms is not None else ""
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
        ui.screen("Профили моделей", section=SECTION)
        bar = ttk.Frame(ui.content)
        bar.pack(fill="x")
        admin = ui.api.allows(Permission.MODEL_PROFILE_MANAGE)
        if admin:
            ui.button("Новый профиль", self.new_profile, bar, primary=True)
        if ui.api.allows(Permission.PROVIDER_MANAGE):
            ui.button("Подключения", self.providers, bar)
        ui.button("Обновить", self.profiles, bar)

        def loaded(profiles):
            if not profiles:
                text = "Добавьте подключение, затем создайте профиль." if admin else "Профилей пока нет."
                ttk.Label(ui.content, text=text, style="Muted.TLabel").pack(anchor="w", pady=14)
                return
            rows = [
                (p.name, PROVIDERS[p.provider_type], p.model_name, p.max_output_tokens or "—",
                 "Доступен" if p.is_enabled and p.provider_enabled else "Отключён")
                for p in profiles
            ]
            columns = [("Профиль", 152), ("Провайдер", 145), ("Модель", 195), ("Токены", 78), ("Статус", 100)]
            open_row = table(ui.content, columns, rows, lambda n: self.profile(profiles[n]))
            ui.button("Открыть профиль", open_row, actions(ui))

        ui.request(ui.api.model_profiles, loaded)

    def providers(self):
        ui = self.ui
        if not ui.api.allows(Permission.PROVIDER_MANAGE):
            return ui.incidents()
        ui.screen("Подключения", self.profiles, section=SECTION)
        bar = ttk.Frame(ui.content)
        bar.pack(fill="x")
        ui.button("Добавить подключение", self.provider, bar, primary=True)
        ui.button("Обновить", self.providers, bar)

        def loaded(items):
            if not items:
                ttk.Label(ui.content, text="Сохранённых подключений пока нет.", style="Muted.TLabel").pack(
                    anchor="w", pady=14,
                )
                return
            rows = [
                (p.name, PROVIDERS[p.provider_type], "Включено" if p.is_enabled else "Отключено",
                 "Да" if p.is_default else "—", "Сохранён" if p.has_api_key else "—") for p in items
            ]
            columns = [("Название", 175), ("Провайдер", 150), ("Статус", 104), ("По умолчанию", 128), ("Ключ", 92)]
            open_row = table(ui.content, columns, rows, lambda n: self.provider(items[n]))
            ui.button("Открыть подключение", open_row, actions(ui), primary=True)
            ui.notice.set("Проверка соединения, ключи и бюджеты доступны в карточке подключения.")

        ui.request(ui.api.providers, loaded)

    def provider(self, item=None):
        ui = self.ui
        if not ui.api.allows(Permission.PROVIDER_MANAGE):
            return ui.incidents()
        ui.screen("Подключение" if item else "Новое подключение", self.providers, section=SECTION)
        bar = actions(ui)
        book = ttk.Notebook(ui.content)
        book.pack(fill="both", expand=True)
        main = tab(book, "Настройки")
        access = tab(book, "Ключ API")
        budget = tab(book, "Лимиты на запуск")
        name = field(main, "Название", item.name if item else "")
        kind = field(main, "Провайдер", PROVIDERS[item.provider_type] if item else "OpenRouter", list(PROVIDERS.values()))
        url = field(main, "Базовый URL", (item.base_url or "") if item else "")
        output = field(main, "Режим ответа", (item.output_mode or "native") if item else "native",
                       ["native", "tool", "prompted"])
        enabled = flag(main, "Включить подключение", item.is_enabled if item else True)
        default = flag(main, "Использовать по умолчанию для этого провайдера", item.is_default if item else False)
        hint(main, "Адрес задаётся со стороны сервера LogWarden. Для OpenRouter адрес фиксирован.")
        stored = bool(item and item.has_api_key)
        key = field(access, "Новый ключ" if stored else "Ключ API", "")
        key.configure(show="•", exportselection=False)
        clear = flag(access, "Удалить сохранённый ключ", False) if stored else None
        hint(access, "Ключ сохранён на сервере. Оставьте поле пустым, чтобы сохранить его." if stored else
             "Сохранённого ключа нет. Если поле пустое, сервер может использовать ключ из окружения.")
        hint(access, "При смене адреса или типа провайдера замените либо удалите сохранённый ключ.")
        limits = {}
        for attr, title in LIMITS.items():
            value = getattr(item, attr, None)
            limits[attr] = field(budget, title, "" if value is None else str(value))
        hint(budget, "Пустое поле снимает ограничение подключения. Лимиты общие для всех агентов этого подключения. "
                     "Общие лимиты сервера продолжают действовать. Ноль кредитов блокирует платный резерв.")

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
                ui.notice.set("Введите корректный ключ или выберите удаление ключа.")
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
                    ui.notice.set(f"{LIMITS[attr]} · проверьте лимит. Укажите целое число от 1 или сумму от 0 для кредитов.")
                else:
                    book.select(main)
                    ui.notice.set("Проверьте название и базовый URL подключения.")
                return
            except ValueError:
                book.select(budget)
                ui.notice.set("Количество запросов, байтов и токенов задаётся целыми числами.")
                return
            if item:
                patch = changes(data, item) | fields
                if "provider_type" in patch and data.is_default:
                    patch["is_default"] = True
                if not patch:
                    ui.notice.set("Нет изменений для сохранения.")
                    return
                if stored and not fields and {"provider_type", "base_url"} & patch.keys():
                    book.select(access)
                    ui.notice.set("Замените или удалите ключ перед сменой адреса или провайдера.")
                    return
                if remove and not confirm(ui, "Удалить ключ?", "Сохранённый ключ будет удалён с сервера."):
                    return
                work = partial(ui.api.update_provider, item.id, ProviderUpdate(**patch))
            else:
                work = partial(ui.api.create_provider, data)
            key.delete(0, "end")
            ui.request(work, self.provider)

        ui.button("Сохранить", save, bar, primary=True)
        if item:
            def delete():
                if confirm(ui, "Удалить подключение?", f"Удалить «{item.name}» и его ключ? Для подключения по умолчанию "
                           "снова будут использоваться настройки окружения сервера."):
                    ui.request(partial(ui.api.delete_provider, item.id), lambda _: self.providers())

            def test():
                ui.request(partial(ui.api.test_provider, item.id), lambda result: ui.notice.set(check_message(result)))

            ui.button("Проверить", test, bar)
            ui.button("Новый профиль", partial(self.new_profile, item.id), bar)
            ui.button("Расходы", partial(show_usage, ui, connection=item), bar)
            ui.button("Удалить", delete, bar).configure(style="Danger.TButton")
            ui.notice.set("Проверка использует сохранённые настройки.")

    def new_profile(self, provider_id=None):
        self.profile(None, provider_id)

    def profile(self, item, provider_id=None):
        ui = self.ui
        if not ui.api.allows(Permission.MODEL_PROFILE_READ):
            return ui.incidents()
        ui.screen("Профиль модели" if item else "Новый профиль", self.profiles, section=SECTION)
        if not ui.api.allows(Permission.MODEL_PROFILE_MANAGE):
            if item:
                for label, value in (
                    ("Название", item.name), ("Провайдер", PROVIDERS[item.provider_type]), ("Модель", item.model_name),
                    ("Температура", item.temperature if item.temperature is not None else "По умолчанию"),
                    ("Лимит токенов", item.max_output_tokens or "По умолчанию"),
                    ("Доступность", "Доступен" if item.is_enabled and item.provider_enabled else "Отключён"),
                ):
                    ttk.Label(ui.content, text=f"{label}    {value}", wraplength=630).pack(anchor="w", pady=4)
            return
        ui.request(ui.api.providers, partial(self.profile_form, item, provider_id))

    def profile_form(self, item, provider_id, providers):
        ui = self.ui
        if not providers:
            ui.notice.set("Сначала добавьте подключение к провайдеру.")
            ui.button("Добавить подключение", self.provider, primary=True)
            return
        bar = actions(ui)
        form = ttk.Frame(ui.content)
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)
        name = field(form, "Название", item.name if item else "")
        labels = [f"{p.name} · {PROVIDERS[p.provider_type]}" + ("" if p.is_enabled else " · отключено") for p in providers]
        selected = item.provider_id if item else provider_id
        index = next((i for i, provider in enumerate(providers) if provider.id == selected), 0)
        if selected and providers[index].id != selected:
            ui.notice.set("Подключение больше недоступно. Обновите список.")
            return
        provider = field(form, "Подключение", labels[index], labels)
        model = ttk.Combobox(form)
        model.grid(row=2, column=1, sticky="ew", pady=2)
        ttk.Label(form, text="Модель").grid(row=2, column=0, sticky="w")
        model.set(item.model_name if item else "")
        temp = field(form, "Температура", item.temperature if item and item.temperature is not None else "")
        limit = field(form, "Выходные токены", item.max_output_tokens if item and item.max_output_tokens else "")
        enabled = flag(form, "Включить профиль", item.is_enabled if item else True)
        hint(form, "Введите модель вручную или загрузите каталог. Температура от 0 до 2. "
                   "Оставьте параметры пустыми, чтобы использовать настройки по умолчанию.")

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
                    ui.notice.set("Каталог пуст. Укажите модель вручную.")
                else:
                    ui.notice.set(f"В каталоге моделей — {len(result.models)}. Выберите модель из списка.")
                    model.focus_set()

            ui.request(partial(ui.api.provider_models, chosen.id), loaded)

        def save():
            try:
                data = ProfileCreate(
                    name=name.get(), provider_id=providers[provider.current()].id, model_name=model.get(),
                    temperature=optional_number(temp, float), max_output_tokens=optional_number(limit),
                    is_enabled=enabled.get(),
                )
            except ValueError:
                ui.notice.set("Проверьте имя и модель, температуру от 0 до 2 и целое число токенов от 1.")
                return
            if item:
                patch = changes(data, item)
                if not patch:
                    ui.notice.set("Нет изменений для сохранения.")
                    return
                work = partial(ui.api.update_model_profile, item.id, ProfileUpdate(**patch))
            else:
                work = partial(ui.api.create_model_profile, data)
            ui.request(work, lambda _: self.profiles())

        ui.button("Сохранить", save, bar, primary=True)
        ui.button("Загрузить каталог", catalog, bar)
        if item:
            def delete():
                if confirm(ui, "Удалить профиль?", f"Удалить профиль «{item.name}»?"):
                    ui.request(partial(ui.api.delete_model_profile, item.id), lambda _: self.profiles())

            ui.button("Удалить", delete, bar).configure(style="Danger.TButton")
