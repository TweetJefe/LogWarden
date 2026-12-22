import tkinter as tk
from tkinter import font, ttk

from logwarden.users.enums import UserRole

PROVIDERS = {"openrouter": "OpenRouter", "ollama": "Ollama", "openai-compatible": "OpenAI-compatible"}
ROLES = {
    "Администратор": UserRole.ADMIN,
    "Инженер": UserRole.ENGINEER,
    "Наблюдатель": UserRole.VIEWER,
}

INK = "#172d32"
TEAL = "#006c60"
PAPER = "#f4f7f6"
MUTED = "#496461"


def role_name(role):
    return next(name for name, value in ROLES.items() if value == role)


def local_time(value):
    return value.astimezone().strftime("%d.%m.%Y %H:%M") if value else "—"


def set_theme(root):
    family = "Inter" if "Inter" in font.families(root) else "Segoe UI"
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", font=(family, 10), background=PAPER, foreground=INK)
    style.configure("TButton", padding=(12, 7))
    style.configure("Primary.TButton", background=TEAL, foreground="white", borderwidth=0)
    style.map("Primary.TButton", background=[("active", "#00564d"), ("pressed", "#00473f")])
    style.configure("Nav.TButton", relief="flat", borderwidth=0, width=0, padding=(4, 6), foreground=MUTED)
    style.configure("Selected.Nav.TButton", background="#d6ede7", foreground=TEAL)
    style.configure("Danger.TButton", foreground="#a72e28")
    style.configure("Title.TLabel", font=(family, 22, "bold"))
    style.configure("Heading.TLabel", font=(family, 13, "bold"))
    style.configure("Muted.TLabel", foreground=MUTED)
    style.configure("Treeview", rowheight=32, background="white", fieldbackground="white")
    style.configure("Treeview.Heading", padding=(5, 6), font=(family, 10, "bold"))
    style.map("Treeview", background=[("selected", TEAL)], foreground=[("selected", "white")])
    return family


def field(form, label, value, choices=None):
    row = form.grid_size()[1]
    ttk.Label(form, text=label).grid(row=row, column=0, sticky="w", padx=(0, 14), pady=2)
    if choices:
        widget = ttk.Combobox(form, values=choices, state="readonly")
        widget.set(value)
    else:
        widget = ttk.Entry(form)
        widget.insert(0, value)
    widget.grid(row=row, column=1, sticky="ew", pady=2)
    return widget


def flag(form, label, value):
    checked = tk.BooleanVar(master=form, value=value)
    ttk.Checkbutton(form, text=label, variable=checked).grid(
        row=form.grid_size()[1], column=1, sticky="w", pady=3,
    )
    return checked


def table(parent, columns, rows, open_row, *, height=3):
    frame = ttk.Frame(parent)
    frame.pack(fill="both", expand=True, pady=(12, 6))
    tree = ttk.Treeview(frame, columns=[c[0] for c in columns], show="headings", selectmode="browse", height=height)
    for name, width in columns:
        tree.heading(name, text=name)
        tree.column(name, width=width, minwidth=60, anchor="w")
    scrollbar = ttk.Scrollbar(frame, command=tree.yview)
    tree.configure(yscrollcommand=scrollbar.set)
    scrollbar.pack(side="right", fill="y")
    tree.pack(fill="both", expand=True)
    for index, row in enumerate(rows):
        tree.insert("", "end", iid=str(index), values=row)

    def open_selected(event=None):
        if open_row is not None and tree.selection():
            open_row(int(tree.selection()[0]))

    tree.bind("<Double-1>", open_selected)
    tree.bind("<Return>", open_selected)
    if rows:
        tree.selection_set("0")
        tree.focus("0")
    return open_selected


def text_panel(parent, family):
    frame = ttk.Frame(parent)
    frame.pack(fill="both", expand=True, pady=(10, 0))
    text = tk.Text(frame, wrap="word", padx=14, pady=12, borderwidth=0, font=(family, 11),
                   background="white", foreground=INK, spacing3=4)
    bar = ttk.Scrollbar(frame, command=text.yview)
    text.configure(yscrollcommand=bar.set)
    bar.pack(side="right", fill="y")
    text.pack(fill="both", expand=True)
    text.tag_configure("heading", font=(family, 13, "bold"), spacing1=10)
    text.tag_configure("reference", foreground=TEAL, underline=True)
    text.tag_configure("highlight", background="#fbe8a4")
    return text
