import ctypes
import json
import os
import re
import sys
import threading
import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, ttk
from PIL import Image, ImageDraw, ImageTk

from folder_ops import (
    apply_color_to_folder,
    install_context_menu,
    is_context_menu_installed,
    reset_folder_color,
    undo_folder_color,
    uninstall_context_menu,
)
from icon_engine import extract_preview_png, recolor_rgba_image
from system_ops import (
    IMAGERES_BACKUP,
    IMAGERES_PATH,
    execute_apply,
    execute_restore,
    has_backup,
    load_config,
    run_elevated_worker,
)

PRESETS = [
    ("Dark Grey", "#4B4F56"),
    ("Charcoal", "#32353A"),
    ("Graphite", "#636870"),
    ("Slate Blue", "#4A607A"),
    ("Teal", "#3B6E73"),
    ("Forest", "#3F6A52"),
    ("Burgundy", "#7A3E48"),
    ("Classic Yellow", "#F5C542"),
]

GRADIENT_PRESETS = [
    ("Obsidian", "#5A606B", "#23262B"),
    ("Steel", "#8E95A0", "#363A42"),
    ("Midnight", "#4A6FA5", "#1F2A3C"),
    ("Ocean", "#2DD4BF", "#1D4ED8"),
    ("Emerald", "#10B981", "#1E3A5F"),
    ("Sunset", "#F97316", "#BE185D"),
]

GRADIENT_DIRECTIONS = [
    ("Diagonal ↘", "diagonal"),
    ("Vertical ↓", "vertical"),
    ("Horizontal →", "horizontal"),
]

APP_VERSION = "1.4.0"

BG_ROOT = "#1E1F22"
BG_CARD = "#2B2D30"
BG_ELEV = "#35383D"
FG_TEXT = "#E6E8EC"
FG_MUTED = "#9AA0A6"
ACCENT = "#4C8BF5"
DANGER = "#C94A4A"


def resource_path(rel_path: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, rel_path)


def hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return "#{:02X}{:02X}{:02X}".format(*rgb)


def parse_hex_input(text: str) -> tuple[int, int, int] | None:
    cleaned = text.strip().lstrip("#")
    if re.fullmatch(r"[0-9a-fA-F]{6}", cleaned):
        return hex_to_rgb(cleaned)
    return None


def build_simulated_thumbnails(size: tuple[int, int]) -> Image.Image:
    """Create crisp miniature photo/document cards to sandwich between folder backplate & frontplate."""
    w, h = size
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)

    lx0, ly0, lx1, ly1 = int(w * 0.16), int(h * 0.30), int(w * 0.56), int(h * 0.78)
    draw.rounded_rectangle([lx0, ly0, lx1, ly1], radius=int(w * 0.03), fill=(242, 244, 248, 255), outline=(210, 214, 220, 255), width=2)
    draw.rectangle([lx0 + 6, ly0 + 6, lx1 - 6, int(ly0 + (ly1 - ly0) * 0.65)], fill=(96, 155, 210, 255))
    draw.polygon(
        [
            (lx0 + 8, int(ly0 + (ly1 - ly0) * 0.64)),
            (int(lx0 + (lx1 - lx0) * 0.42), int(ly0 + (ly1 - ly0) * 0.36)),
            (int(lx0 + (lx1 - lx0) * 0.75), int(ly0 + (ly1 - ly0) * 0.64)),
        ],
        fill=(62, 114, 168, 255),
    )

    rx0, ry0, rx1, ry1 = int(w * 0.46), int(h * 0.24), int(w * 0.84), int(h * 0.76)
    draw.rounded_rectangle([rx0, ry0, rx1, ry1], radius=int(w * 0.03), fill=(252, 252, 254, 255), outline=(205, 210, 216, 255), width=2)
    for idx in range(4):
        line_y = int(ry0 + 16 + idx * 14)
        line_end = rx1 - 12 if idx < 3 else int(rx0 + (rx1 - rx0) * 0.62)
        draw.line([(rx0 + 12, line_y), (line_end, line_y)], fill=(168, 174, 184, 255), width=4)

    return layer


class FolderTintApp:
    def __init__(self, root: tk.Tk, initial_folder: str | None = None) -> None:
        self.root = root
        self.root.title(f"FolderTint v{APP_VERSION} — Windows 11 Folder Color")
        self.root.configure(bg=BG_ROOT)
        self.root.resizable(False, True)

        try:
            self.root.iconbitmap(resource_path(os.path.join("assets", "foldertint.ico")))
        except Exception:
            pass

        self._photo_logo = None
        source_mun = IMAGERES_BACKUP if os.path.isfile(IMAGERES_BACKUP) else IMAGERES_PATH
        self.base_closed = extract_preview_png(source_mun, 3)
        self.base_back = extract_preview_png(source_mun, 5)
        self.base_front = extract_preview_png(source_mun, 6)
        self.sim_thumbs = build_simulated_thumbnails(self.base_back.size)

        cfg = load_config()
        self.selected_rgb = tuple(cfg.get("target_rgb", [75, 79, 86]))
        cfg_rgb2 = cfg.get("target_rgb2")
        self.selected_rgb2 = tuple(cfg_rgb2) if cfg_rgb2 else (35, 38, 43)

        saved_mode = str(cfg.get("gradient_mode", "solid"))
        self.is_gradient = tk.BooleanVar(value=saved_mode != "solid")
        self.direction_var = tk.StringVar(value=saved_mode if saved_mode != "solid" else "diagonal")

        self.scope_var = tk.StringVar(value="folder" if initial_folder else "system")
        self.folder_var = tk.StringVar(value=initial_folder or "")

        self.hex1_var = tk.StringVar(value=rgb_to_hex(self.selected_rgb))
        self.hex2_var = tk.StringVar(value=rgb_to_hex(self.selected_rgb2))

        self.brightness_var = tk.DoubleVar(value=float(cfg.get("brightness", 1.0)))
        self.saturation_var = tk.DoubleVar(value=float(cfg.get("saturation_scale", 1.0)))
        self.shell32_var = tk.BooleanVar(value=bool(cfg.get("include_shell32", True)))
        self.busy = False

        self._photo_empty = None
        self._photo_preview = None
        self._grad_photos = []
        self._update_job = None

        self._configure_styles()
        self._build_ui()
        self._sync_scope_ui()
        self._sync_mode_ui()
        self._refresh_previews()
        self._refresh_context_menu_ui()
        self._refresh_status()

    def _configure_styles(self) -> None:
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TScale", background=BG_CARD, troughcolor=BG_ELEV, sliderrelief="flat")
        style.configure("TCheckbutton", background=BG_CARD, foreground=FG_TEXT, font=("Segoe UI", 9))
        style.map("TCheckbutton", background=[("active", BG_CARD)], foreground=[("active", FG_TEXT)])
        style.configure("TRadiobutton", background=BG_CARD, foreground=FG_TEXT, font=("Segoe UI", 9))
        style.map("TRadiobutton", background=[("active", BG_CARD)], foreground=[("active", FG_TEXT)])

    def _build_ui(self) -> None:
        outer = tk.Frame(self.root, bg=BG_ROOT, padx=20, pady=14)
        outer.pack(fill="both", expand=True)

        header_row = tk.Frame(outer, bg=BG_ROOT)
        header_row.pack(fill="x", pady=(0, 10))

        try:
            logo_img = Image.open(resource_path(os.path.join("assets", "foldertint_logo.png"))).convert("RGBA")
            logo_img = logo_img.resize((40, 40), Image.Resampling.LANCZOS)
            self._photo_logo = ImageTk.PhotoImage(logo_img)
            tk.Label(header_row, image=self._photo_logo, bg=BG_ROOT).pack(side="left", padx=(0, 10))
        except Exception:
            pass

        title_col = tk.Frame(header_row, bg=BG_ROOT)
        title_col.pack(side="left", fill="x", expand=True)
        title_line = tk.Frame(title_col, bg=BG_ROOT)
        title_line.pack(anchor="w")
        tk.Label(title_line, text="FolderTint", font=("Segoe UI Semibold", 15), bg=BG_ROOT, fg=FG_TEXT).pack(side="left")
        tk.Label(
            title_line,
            text=f"v{APP_VERSION}",
            font=("Segoe UI Semibold", 9),
            bg=BG_ELEV,
            fg=FG_MUTED,
            padx=6,
            pady=1,
        ).pack(side="left", padx=(8, 0))
        tk.Label(
            title_col,
            text="Recolor Windows 11 folders globally (with live previews) or tint individual folders.",
            font=("Segoe UI", 9),
            bg=BG_ROOT,
            fg=FG_MUTED,
        ).pack(anchor="w")

        # Scope Card
        scope_card = tk.Frame(outer, bg=BG_CARD, padx=14, pady=10)
        scope_card.pack(fill="x", pady=(0, 10))

        scope_row = tk.Frame(scope_card, bg=BG_CARD)
        scope_row.pack(fill="x")
        tk.Label(scope_row, text="Apply To", font=("Segoe UI Semibold", 9), bg=BG_CARD, fg=FG_TEXT).pack(side="left", padx=(0, 12))
        ttk.Radiobutton(
            scope_row,
            text="All Windows Folders (Default + Previews)",
            variable=self.scope_var,
            value="system",
            command=self._on_scope_change,
        ).pack(side="left", padx=(0, 12))
        ttk.Radiobutton(
            scope_row,
            text="Individual Folder",
            variable=self.scope_var,
            value="folder",
            command=self._on_scope_change,
        ).pack(side="left")

        self.folder_picker_frame = tk.Frame(scope_card, bg=BG_CARD)
        fp_row = tk.Frame(self.folder_picker_frame, bg=BG_CARD)
        fp_row.pack(fill="x", pady=(8, 2))
        tk.Label(fp_row, text="Folder", width=7, anchor="w", font=("Segoe UI", 9), bg=BG_CARD, fg=FG_TEXT).pack(side="left")
        tk.Entry(
            fp_row,
            textvariable=self.folder_var,
            font=("Segoe UI", 9),
            bg=BG_ELEV,
            fg=FG_TEXT,
            insertbackground=FG_TEXT,
            relief="flat",
        ).pack(side="left", fill="x", expand=True, padx=(0, 8), ipady=3)
        tk.Button(
            fp_row,
            text="Browse…",
            font=("Segoe UI", 9),
            bg=BG_ELEV,
            fg=FG_TEXT,
            activebackground="#44484E",
            activeforeground=FG_TEXT,
            relief="flat",
            padx=10,
            pady=2,
            cursor="hand2",
            command=self._browse_folder,
        ).pack(side="left")
        tk.Label(
            self.folder_picker_frame,
            text="Applies instantly without Admin and includes live previews of the folder's files.",
            font=("Segoe UI", 8),
            bg=BG_CARD,
            fg=FG_MUTED,
        ).pack(anchor="w")

        # Live Preview Card
        preview_card = tk.Frame(outer, bg=BG_CARD, padx=16, pady=6)
        preview_card.pack(fill="x", pady=(0, 8))

        preview_row = tk.Frame(preview_card, bg=BG_CARD)
        preview_row.pack(fill="x")

        left_box = tk.Frame(preview_row, bg=BG_CARD)
        left_box.pack(side="left", expand=True)
        self.lbl_empty_img = tk.Label(left_box, bg=BG_CARD)
        self.lbl_empty_img.pack()
        tk.Label(left_box, text="Empty / Custom Folder", font=("Segoe UI", 8), bg=BG_CARD, fg=FG_MUTED).pack(pady=(2, 0))

        right_box = tk.Frame(preview_row, bg=BG_CARD)
        right_box.pack(side="left", expand=True)
        self.lbl_preview_img = tk.Label(right_box, bg=BG_CARD)
        self.lbl_preview_img.pack()
        tk.Label(right_box, text="Global Folder with Previews", font=("Segoe UI", 8), bg=BG_CARD, fg=FG_MUTED).pack(pady=(2, 0))

        # Color & Gradient Card
        color_card = tk.Frame(outer, bg=BG_CARD, padx=16, pady=10)
        color_card.pack(fill="x", pady=(0, 10))

        mode_row = tk.Frame(color_card, bg=BG_CARD)
        mode_row.pack(fill="x", pady=(0, 8))
        tk.Label(mode_row, text="Style", font=("Segoe UI Semibold", 10), bg=BG_CARD, fg=FG_TEXT).pack(side="left", padx=(0, 14))
        ttk.Radiobutton(mode_row, text="Solid Color", variable=self.is_gradient, value=False, command=self._on_mode_change).pack(side="left", padx=(0, 12))
        ttk.Radiobutton(mode_row, text="2-Color Gradient", variable=self.is_gradient, value=True, command=self._on_mode_change).pack(side="left")

        self.swatch_container = tk.Frame(color_card, bg=BG_CARD)
        self.swatch_container.pack(fill="x", pady=(0, 8))

        self.solid_swatch_frame = tk.Frame(self.swatch_container, bg=BG_CARD)
        for _name, hex_code in PRESETS:
            tk.Button(
                self.solid_swatch_frame,
                bg=hex_code,
                activebackground=hex_code,
                width=4,
                height=1,
                relief="flat",
                bd=0,
                cursor="hand2",
                command=lambda h=hex_code: self._set_color1(hex_to_rgb(h)),
            ).pack(side="left", padx=(0, 6))

        self.grad_swatch_frame = tk.Frame(self.swatch_container, bg=BG_CARD)
        for name, h1, h2 in GRADIENT_PRESETS:
            img = self._make_gradient_swatch(hex_to_rgb(h1), hex_to_rgb(h2))
            self._grad_photos.append(img)
            tk.Button(
                self.grad_swatch_frame,
                image=img,
                text=name,
                compound="top",
                font=("Segoe UI", 7),
                bg=BG_CARD,
                fg=FG_MUTED,
                activebackground=BG_ELEV,
                activeforeground=FG_TEXT,
                relief="flat",
                bd=0,
                padx=2,
                cursor="hand2",
                command=lambda a=h1, b=h2: self._apply_gradient_preset(a, b),
            ).pack(side="left", padx=(0, 6))

        c1_row = tk.Frame(color_card, bg=BG_CARD)
        c1_row.pack(fill="x", pady=(0, 6))
        self.lbl_c1 = tk.Label(c1_row, text="Color 1", width=8, anchor="w", font=("Segoe UI", 9), bg=BG_CARD, fg=FG_TEXT)
        self.lbl_c1.pack(side="left")
        self.btn_swatch1 = tk.Button(c1_row, bg=rgb_to_hex(self.selected_rgb), width=4, relief="flat", cursor="hand2", command=lambda: self._pick_custom_color(1))
        self.btn_swatch1.pack(side="left", padx=(0, 8))
        self.entry_hex1 = tk.Entry(c1_row, textvariable=self.hex1_var, width=9, font=("Consolas", 10), bg=BG_ELEV, fg=FG_TEXT, insertbackground=FG_TEXT, relief="flat")
        self.entry_hex1.pack(side="left", padx=(0, 8), ipady=2)
        self.entry_hex1.bind("<Return>", lambda _e: self._on_hex_commit(1))
        self.entry_hex1.bind("<FocusOut>", lambda _e: self._on_hex_commit(1))
        self.hex1_var.trace_add("write", lambda *_: self._on_hex_typing(1))
        tk.Button(c1_row, text="Pick…", font=("Segoe UI", 9), bg=BG_ELEV, fg=FG_TEXT, activebackground="#44484E", activeforeground=FG_TEXT, relief="flat", padx=10, pady=2, cursor="hand2", command=lambda: self._pick_custom_color(1)).pack(side="left")

        self.grad_controls_frame = tk.Frame(color_card, bg=BG_CARD)
        c2_row = tk.Frame(self.grad_controls_frame, bg=BG_CARD)
        c2_row.pack(fill="x", pady=(0, 6))
        tk.Label(c2_row, text="Color 2", width=8, anchor="w", font=("Segoe UI", 9), bg=BG_CARD, fg=FG_TEXT).pack(side="left")
        self.btn_swatch2 = tk.Button(c2_row, bg=rgb_to_hex(self.selected_rgb2), width=4, relief="flat", cursor="hand2", command=lambda: self._pick_custom_color(2))
        self.btn_swatch2.pack(side="left", padx=(0, 8))
        self.entry_hex2 = tk.Entry(c2_row, textvariable=self.hex2_var, width=9, font=("Consolas", 10), bg=BG_ELEV, fg=FG_TEXT, insertbackground=FG_TEXT, relief="flat")
        self.entry_hex2.pack(side="left", padx=(0, 8), ipady=2)
        self.entry_hex2.bind("<Return>", lambda _e: self._on_hex_commit(2))
        self.entry_hex2.bind("<FocusOut>", lambda _e: self._on_hex_commit(2))
        self.hex2_var.trace_add("write", lambda *_: self._on_hex_typing(2))
        tk.Button(c2_row, text="Pick…", font=("Segoe UI", 9), bg=BG_ELEV, fg=FG_TEXT, activebackground="#44484E", activeforeground=FG_TEXT, relief="flat", padx=10, pady=2, cursor="hand2", command=lambda: self._pick_custom_color(2)).pack(side="left", padx=(0, 6))
        tk.Button(c2_row, text="⇄ Swap", font=("Segoe UI", 9), bg=BG_ELEV, fg=FG_TEXT, activebackground="#44484E", activeforeground=FG_TEXT, relief="flat", padx=8, pady=2, cursor="hand2", command=self._swap_colors).pack(side="left")

        dir_row = tk.Frame(self.grad_controls_frame, bg=BG_CARD)
        dir_row.pack(fill="x", pady=(2, 0))
        tk.Label(dir_row, text="Direction", width=8, anchor="w", font=("Segoe UI", 9), bg=BG_CARD, fg=FG_TEXT).pack(side="left")
        for label, val in GRADIENT_DIRECTIONS:
            ttk.Radiobutton(dir_row, text=label, variable=self.direction_var, value=val, command=self._on_direction_change).pack(side="left", padx=(0, 10))

        # Fine-tuning Card
        tune_card = tk.Frame(outer, bg=BG_CARD, padx=16, pady=8)
        tune_card.pack(fill="x", pady=(0, 10))

        self._add_slider(tune_card, "Brightness", self.brightness_var, 0.60, 1.40)
        self._add_slider(tune_card, "Saturation", self.saturation_var, 0.00, 1.50)

        self.chk_shell32 = ttk.Checkbutton(
            tune_card,
            text="Also tint legacy dialog folders (shell32.dll.mun)",
            variable=self.shell32_var,
        )
        self.chk_shell32.pack(anchor="w", pady=(4, 0))

        # Action Buttons
        btn_row = tk.Frame(outer, bg=BG_ROOT)
        btn_row.pack(fill="x", pady=(0, 8))

        self.btn_apply = tk.Button(
            btn_row,
            text="Apply to Windows",
            font=("Segoe UI Semibold", 10),
            bg=ACCENT,
            fg="#FFFFFF",
            activebackground="#3B78E0",
            activeforeground="#FFFFFF",
            relief="flat",
            padx=18,
            pady=8,
            cursor="hand2",
            command=self._on_apply,
        )
        self.btn_apply.pack(side="left", fill="x", expand=True, padx=(0, 8))

        self.btn_undo = tk.Button(
            btn_row,
            text="Undo This Folder",
            font=("Segoe UI", 10),
            bg=BG_ELEV,
            fg=FG_TEXT,
            activebackground="#44484E",
            activeforeground="#FFFFFF",
            relief="flat",
            padx=12,
            pady=8,
            cursor="hand2",
            command=self._on_undo_folder,
        )

        self.btn_restore = tk.Button(
            btn_row,
            text="Restore Original Yellow",
            font=("Segoe UI", 10),
            bg=BG_ELEV,
            fg=FG_TEXT,
            activebackground=DANGER,
            activeforeground="#FFFFFF",
            relief="flat",
            padx=14,
            pady=8,
            cursor="hand2",
            command=self._on_restore,
        )
        self.btn_restore.pack(side="left")

        # Right-Click Menu Bar
        ctx_card = tk.Frame(outer, bg=BG_CARD, padx=14, pady=8)
        ctx_card.pack(fill="x", pady=(0, 8))
        self.lbl_ctx = tk.Label(ctx_card, text="", font=("Segoe UI", 8), bg=BG_CARD, fg=FG_MUTED)
        self.lbl_ctx.pack(side="left")
        self.btn_ctx = tk.Button(
            ctx_card,
            text="",
            font=("Segoe UI", 8),
            bg=BG_ELEV,
            fg=FG_TEXT,
            activebackground="#44484E",
            activeforeground=FG_TEXT,
            relief="flat",
            padx=10,
            pady=3,
            cursor="hand2",
            command=self._on_toggle_context_menu,
        )
        self.btn_ctx.pack(side="right")

        self.lbl_status = tk.Label(outer, text="", font=("Segoe UI", 8), bg=BG_ROOT, fg=FG_MUTED, anchor="w")
        self.lbl_status.pack(fill="x")

    def _make_gradient_swatch(self, c1: tuple[int, int, int], c2: tuple[int, int, int]) -> ImageTk.PhotoImage:
        w, h = 42, 18
        img = Image.new("RGB", (w, h))
        px = []
        for y in range(h):
            for x in range(w):
                t = ((x / (w - 1)) + (y / (h - 1))) * 0.5
                px.append((
                    int(c1[0] + (c2[0] - c1[0]) * t),
                    int(c1[1] + (c2[1] - c1[1]) * t),
                    int(c1[2] + (c2[2] - c1[2]) * t),
                ))
        img.putdata(px)
        return ImageTk.PhotoImage(img)

    def _add_slider(self, parent: tk.Frame, label: str, var: tk.DoubleVar, min_v: float, max_v: float) -> None:
        row = tk.Frame(parent, bg=BG_CARD)
        row.pack(fill="x", pady=2)
        tk.Label(row, text=label, width=11, anchor="w", font=("Segoe UI", 9), bg=BG_CARD, fg=FG_TEXT).pack(side="left")
        scale = ttk.Scale(
            row,
            from_=min_v,
            to=max_v,
            variable=var,
            orient="horizontal",
            command=lambda _val: self._schedule_preview_refresh(),
        )
        scale.pack(side="left", fill="x", expand=True, padx=(4, 8))
        val_lbl = tk.Label(row, text=f"{var.get():.2f}", width=5, anchor="e", font=("Consolas", 9), bg=BG_CARD, fg=FG_MUTED)
        val_lbl.pack(side="right")
        var.trace_add("write", lambda *_: val_lbl.config(text=f"{var.get():.2f}"))

    def _sync_scope_ui(self) -> None:
        if self.scope_var.get() == "folder":
            self.folder_picker_frame.pack(fill="x")
            self.chk_shell32.pack_forget()
            self.btn_apply.config(text="Apply to Folder")
            self.btn_restore.pack_forget()
            self.btn_undo.pack(side="left", padx=(0, 8))
            self.btn_restore.config(text="Reset This Folder")
            self.btn_restore.pack(side="left")
        else:
            self.folder_picker_frame.pack_forget()
            self.chk_shell32.pack(anchor="w", pady=(4, 0))
            self.btn_apply.config(text="Apply to Windows")
            self.btn_undo.pack_forget()
            self.btn_restore.config(text="Restore Original Yellow")

    def _on_scope_change(self) -> None:
        self._sync_scope_ui()
        self._refresh_status()

    def _browse_folder(self) -> None:
        initial = self.folder_var.get().strip() or os.path.expanduser("~")
        chosen = filedialog.askdirectory(initialdir=initial, title="Choose Folder to Tint")
        if chosen:
            self.folder_var.set(os.path.normpath(chosen))

    def _sync_mode_ui(self) -> None:
        if self.is_gradient.get():
            self.solid_swatch_frame.pack_forget()
            self.grad_swatch_frame.pack(fill="x")
            self.grad_controls_frame.pack(fill="x")
            self.lbl_c1.config(text="Color 1")
        else:
            self.grad_swatch_frame.pack_forget()
            self.grad_controls_frame.pack_forget()
            self.solid_swatch_frame.pack(fill="x")
            self.lbl_c1.config(text="Color")

    def _on_mode_change(self) -> None:
        self._sync_mode_ui()
        self._refresh_previews()
        self._refresh_status()

    def _on_direction_change(self) -> None:
        self._refresh_previews()
        self._refresh_status()

    def _set_color1(self, rgb: tuple[int, int, int]) -> None:
        self.selected_rgb = rgb
        hex_str = rgb_to_hex(rgb)
        self.btn_swatch1.config(bg=hex_str, activebackground=hex_str)
        if self.hex1_var.get().strip().upper() != hex_str:
            self.hex1_var.set(hex_str)
        self._refresh_previews()
        self._refresh_status()

    def _set_color2(self, rgb: tuple[int, int, int]) -> None:
        self.selected_rgb2 = rgb
        hex_str = rgb_to_hex(rgb)
        self.btn_swatch2.config(bg=hex_str, activebackground=hex_str)
        if self.hex2_var.get().strip().upper() != hex_str:
            self.hex2_var.set(hex_str)
        self._refresh_previews()
        self._refresh_status()

    def _apply_gradient_preset(self, h1: str, h2: str) -> None:
        self._set_color1(hex_to_rgb(h1))
        self._set_color2(hex_to_rgb(h2))

    def _swap_colors(self) -> None:
        c1, c2 = self.selected_rgb, self.selected_rgb2
        self._set_color1(c2)
        self._set_color2(c1)

    def _pick_custom_color(self, slot: int) -> None:
        current = self.selected_rgb if slot == 1 else self.selected_rgb2
        chosen = colorchooser.askcolor(color=rgb_to_hex(current), title=f"Choose Color {slot}")
        if chosen and chosen[0]:
            rgb = tuple(int(round(c)) for c in chosen[0])
            if slot == 1:
                self._set_color1(rgb)
            else:
                self._set_color2(rgb)

    def _on_hex_typing(self, slot: int) -> None:
        raw = self.hex1_var.get() if slot == 1 else self.hex2_var.get()
        parsed = parse_hex_input(raw)
        if parsed is not None:
            if slot == 1 and parsed != self.selected_rgb:
                self.selected_rgb = parsed
                self.btn_swatch1.config(bg=rgb_to_hex(parsed))
                self._schedule_preview_refresh()
                self._refresh_status()
            elif slot == 2 and parsed != self.selected_rgb2:
                self.selected_rgb2 = parsed
                self.btn_swatch2.config(bg=rgb_to_hex(parsed))
                self._schedule_preview_refresh()
                self._refresh_status()

    def _on_hex_commit(self, slot: int) -> None:
        raw = self.hex1_var.get() if slot == 1 else self.hex2_var.get()
        parsed = parse_hex_input(raw)
        if parsed is not None:
            if slot == 1:
                self._set_color1(parsed)
            else:
                self._set_color2(parsed)
        else:
            if slot == 1:
                self.hex1_var.set(rgb_to_hex(self.selected_rgb))
            else:
                self.hex2_var.set(rgb_to_hex(self.selected_rgb2))

    def _schedule_preview_refresh(self) -> None:
        if self._update_job is not None:
            self.root.after_cancel(self._update_job)
        self._update_job = self.root.after(45, self._refresh_previews)

    def _current_gradient_params(self) -> tuple[tuple[int, int, int] | None, str]:
        if self.is_gradient.get():
            return self.selected_rgb2, self.direction_var.get()
        return None, "solid"

    def _refresh_previews(self) -> None:
        self._update_job = None
        b = self.brightness_var.get()
        s = self.saturation_var.get()
        rgb1 = self.selected_rgb
        rgb2, gmode = self._current_gradient_params()

        empty_img = recolor_rgba_image(
            self.base_closed,
            rgb1,
            brightness=b,
            saturation_scale=s,
            target_rgb2=rgb2,
            gradient_mode=gmode,
        ).resize((104, 104), Image.Resampling.LANCZOS)

        back_img = recolor_rgba_image(
            self.base_back,
            rgb1,
            brightness=b,
            saturation_scale=s,
            target_rgb2=rgb2,
            gradient_mode=gmode,
        )
        front_img = recolor_rgba_image(
            self.base_front,
            rgb1,
            brightness=b,
            saturation_scale=s,
            target_rgb2=rgb2,
            gradient_mode=gmode,
        )
        composed = Image.alpha_composite(back_img, self.sim_thumbs)
        composed = Image.alpha_composite(composed, front_img).resize((104, 104), Image.Resampling.LANCZOS)

        self._photo_empty = ImageTk.PhotoImage(empty_img)
        self._photo_preview = ImageTk.PhotoImage(composed)
        self.lbl_empty_img.config(image=self._photo_empty)
        self.lbl_preview_img.config(image=self._photo_preview)

    def _refresh_context_menu_ui(self) -> None:
        installed = is_context_menu_installed()
        if installed:
            self.lbl_ctx.config(text="Right-click menu: Installed (Win 11: Show more options → FolderTint)")
            self.btn_ctx.config(text="Remove from Right-Click Menu")
        else:
            self.lbl_ctx.config(text="Right-click menu: Not installed")
            self.btn_ctx.config(text="Add to Right-Click Menu")

    def _on_toggle_context_menu(self) -> None:
        if is_context_menu_installed():
            ok, msg = uninstall_context_menu()
        else:
            ico_src = resource_path(os.path.join("assets", "foldertint.ico"))
            ok, msg = install_context_menu(ico_src)
        self._refresh_context_menu_ui()
        if ok:
            messagebox.showinfo("FolderTint", msg)
        else:
            messagebox.showerror("FolderTint", msg)

    def _refresh_status(self) -> None:
        backup_txt = "Backup: Ready" if has_backup() else "Backup: Created automatically on first global Apply"
        if self.is_gradient.get():
            sel_txt = f"Gradient ({self.direction_var.get()}): {rgb_to_hex(self.selected_rgb)} → {rgb_to_hex(self.selected_rgb2)}"
        else:
            sel_txt = f"Solid: {rgb_to_hex(self.selected_rgb)}"
        self.lbl_status.config(text=f"{sel_txt}   |   {backup_txt}")

    def _set_busy(self, busy: bool, status_text: str | None = None) -> None:
        self.busy = busy
        state = "disabled" if busy else "normal"
        self.btn_apply.config(state=state)
        self.btn_restore.config(state=state)
        if status_text:
            self.lbl_status.config(text=status_text)

    def _on_apply(self) -> None:
        if self.busy:
            return
        rgb2, gmode = self._current_gradient_params()

        if self.scope_var.get() == "folder":
            folder = self.folder_var.get().strip()
            if not folder:
                messagebox.showwarning("FolderTint", "Please choose a folder first.")
                return
            ok, msg = apply_color_to_folder(
                folder,
                self.selected_rgb,
                brightness=round(self.brightness_var.get(), 3),
                saturation_scale=round(self.saturation_var.get(), 3),
                target_rgb2=rgb2,
                gradient_mode=gmode,
            )
            if ok:
                messagebox.showinfo("FolderTint", msg)
            else:
                messagebox.showerror("FolderTint", msg)
            return

        desc = (
            f"gradient {rgb_to_hex(self.selected_rgb)} → {rgb_to_hex(rgb2)} ({gmode})"
            if rgb2
            else rgb_to_hex(self.selected_rgb)
        )
        if not messagebox.askyesno(
            "Apply Folder Color",
            f"Apply {desc} to Windows 11 folders?\n\n"
            "This will request Administrator permission, back up your original icons, "
            "and briefly restart File Explorer.",
        ):
            return

        payload = {
            "action": "apply",
            "target_rgb": list(self.selected_rgb),
            "target_rgb2": list(rgb2) if rgb2 else None,
            "gradient_mode": gmode,
            "brightness": round(self.brightness_var.get(), 3),
            "saturation_scale": round(self.saturation_var.get(), 3),
            "include_shell32": bool(self.shell32_var.get()),
        }
        self._run_worker_async(payload, "Applying folder color and restarting Explorer...")

    def _on_undo_folder(self) -> None:
        if self.busy:
            return
        folder = self.folder_var.get().strip()
        if not folder:
            messagebox.showwarning("FolderTint", "Please choose a folder first.")
            return
        ok, msg = undo_folder_color(folder)
        if ok:
            messagebox.showinfo("FolderTint", msg)
        else:
            messagebox.showerror("FolderTint", msg)

    def _on_restore(self) -> None:
        if self.busy:
            return
        if self.scope_var.get() == "folder":
            folder = self.folder_var.get().strip()
            if not folder:
                messagebox.showwarning("FolderTint", "Please choose a folder first.")
                return
            ok, msg = reset_folder_color(folder)
            if ok:
                messagebox.showinfo("FolderTint", msg)
            else:
                messagebox.showerror("FolderTint", msg)
            return

        if not messagebox.askyesno(
            "Restore Original Icons",
            "Restore the original Windows 11 yellow folder icons?\n\n"
            "This will request Administrator permission and briefly restart File Explorer.",
        ):
            return
        self._run_worker_async({"action": "restore"}, "Restoring original folder icons...")

    def _run_worker_async(self, payload: dict, busy_msg: str) -> None:
        self._set_busy(True, busy_msg)

        def _task():
            ok, msg = run_elevated_worker(payload)
            self.root.after(0, lambda: self._on_worker_done(ok, msg))

        threading.Thread(target=_task, daemon=True).start()

    def _on_worker_done(self, ok: bool, msg: str) -> None:
        self._set_busy(False)
        self._refresh_status()
        if ok:
            messagebox.showinfo("FolderTint", msg)
        else:
            messagebox.showerror("FolderTint", msg)


def run_worker_cli(payload_path: str, result_path: str) -> int:
    try:
        with open(payload_path, "r", encoding="utf-8") as f:
            payload = json.load(f)
        action = payload.get("action")
        if action == "apply":
            rgb2 = payload.get("target_rgb2")
            ok, msg = execute_apply(
                tuple(payload["target_rgb"]),
                float(payload.get("brightness", 1.0)),
                float(payload.get("saturation_scale", 1.0)),
                bool(payload.get("include_shell32", True)),
                tuple(rgb2) if rgb2 else None,
                str(payload.get("gradient_mode", "solid")),
            )
        elif action == "restore":
            ok, msg = execute_restore()
        else:
            ok, msg = False, f"Unknown action: {action}"
    except Exception as exc:
        ok, msg = False, str(exc)

    with open(result_path, "w", encoding="utf-8") as f:
        json.dump({"ok": ok, "message": msg}, f)
    return 0 if ok else 1


def _get_arg_value(args: list[str], flag: str) -> str | None:
    if flag in args:
        idx = args.index(flag)
        if idx + 1 < len(args):
            return args[idx + 1]
    return None


def main() -> None:
    args = sys.argv[1:]
    if len(args) >= 3 and args[0] == "--worker":
        sys.exit(run_worker_cli(args[1], args[2]))

    tint_folder = _get_arg_value(args, "--tint-folder")
    if tint_folder is not None:
        c1_hex = _get_arg_value(args, "--color") or "#4B4F56"
        c2_hex = _get_arg_value(args, "--color2")
        gmode = _get_arg_value(args, "--gradient") or ("diagonal" if c2_hex else "solid")
        rgb1 = parse_hex_input(c1_hex) or (75, 79, 86)
        rgb2 = parse_hex_input(c2_hex) if c2_hex else None
        ok, _ = apply_color_to_folder(tint_folder, rgb1, target_rgb2=rgb2, gradient_mode=gmode)
        sys.exit(0 if ok else 1)

    reset_target = _get_arg_value(args, "--reset-folder")
    if reset_target is not None:
        ok, _ = reset_folder_color(reset_target)
        sys.exit(0 if ok else 1)

    undo_target = _get_arg_value(args, "--undo-folder")
    if undo_target is not None:
        ok, _ = undo_folder_color(undo_target)
        sys.exit(0 if ok else 1)

    if "--refresh-menu" in args:
        if is_context_menu_installed():
            ico_src = resource_path(os.path.join("assets", "foldertint.ico"))
            ok, _ = install_context_menu(ico_src)
            sys.exit(0 if ok else 1)
        sys.exit(0)

    initial_folder = _get_arg_value(args, "--folder")

    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("FolderTint.App.1")
    except Exception:
        pass

    root = tk.Tk()
    FolderTintApp(root, initial_folder=initial_folder)
    root.mainloop()


if __name__ == "__main__":
    main()
