import ctypes
from ctypes import wintypes
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import winreg

from PIL import Image, ImageDraw, ImageOps

from icon_engine import extract_preview_png, recolor_rgba_image
from system_ops import APP_DATA_DIR, IMAGERES_BACKUP, IMAGERES_PATH

FOLDER_ICONS_DIR = os.path.join(APP_DATA_DIR, "folder_icons")
MENU_ICONS_DIR = os.path.join(APP_DATA_DIR, "menu_icons")
FOLDER_HISTORY_PATH = os.path.join(APP_DATA_DIR, "folder_history.json")

FILE_ATTRIBUTE_READONLY = 0x00000001
FILE_ATTRIBUTE_HIDDEN = 0x00000002
FILE_ATTRIBUTE_SYSTEM = 0x00000004
FILE_ATTRIBUTE_NORMAL = 0x00000080
INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF

SHCNE_UPDATEDIR = 0x00001000
SHCNE_UPDATEITEM = 0x00002000
SHCNF_PATHW = 0x0005
SHCNF_FLUSH = 0x1000

FCS_FORCEWRITE = 0x00000002
FCSM_ICONFILE = 0x00000010

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}


class SHFOLDERCUSTOMSETTINGS(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("dwMask", wintypes.DWORD),
        ("pvid", ctypes.c_void_p),
        ("pszWebViewTemplate", wintypes.LPWSTR),
        ("cchWebViewTemplate", wintypes.DWORD),
        ("pszWebViewTemplateVersion", wintypes.LPWSTR),
        ("pszInfoTip", wintypes.LPWSTR),
        ("cchInfoTip", wintypes.DWORD),
        ("pclsid", ctypes.c_void_p),
        ("dwFlags", wintypes.DWORD),
        ("pszIconFile", wintypes.LPWSTR),
        ("cchIconFile", wintypes.DWORD),
        ("iIconIndex", ctypes.c_int),
        ("pszLogo", wintypes.LPWSTR),
        ("cchLogo", wintypes.DWORD),
    ]


SHELL_MENU_KEY = r"Software\Classes\Directory\shell\FolderTint"
CONTEXT_MENU_KEY = r"Software\Classes\Directory\ContextMenus\FolderTint"

QUICK_MENU_PRESETS = [
    ("02_darkgrey", "Dark Grey", "#4B4F56", None, "solid", True),
    ("03_charcoal", "Charcoal", "#32353A", None, "solid", False),
    ("04_slate", "Slate Blue", "#4A607A", None, "solid", False),
    ("05_teal", "Teal", "#3B6E73", None, "solid", False),
    ("06_forest", "Forest", "#3F6A52", None, "solid", False),
    ("07_burgundy", "Burgundy", "#7A3E48", None, "solid", False),
    ("08_obsidian", "Obsidian Gradient", "#5A606B", "#23262B", "diagonal", False),
    ("09_ocean", "Ocean Gradient", "#2DD4BF", "#1D4ED8", "diagonal", False),
]

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.GetFileAttributesW.argtypes = [wintypes.LPCWSTR]
kernel32.GetFileAttributesW.restype = wintypes.DWORD
kernel32.SetFileAttributesW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
kernel32.SetFileAttributesW.restype = wintypes.BOOL

shell32 = ctypes.WinDLL("shell32", use_last_error=True)
shell32.SHChangeNotify.argtypes = [ctypes.c_long, wintypes.UINT, wintypes.LPCWSTR, wintypes.LPCWSTR]
shell32.SHChangeNotify.restype = None
shell32.SHGetSetFolderCustomSettings.argtypes = [
    ctypes.POINTER(SHFOLDERCUSTOMSETTINGS),
    wintypes.LPCWSTR,
    wintypes.DWORD,
]
shell32.SHGetSetFolderCustomSettings.restype = ctypes.c_long


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _norm_key(folder_path: str) -> str:
    return os.path.normcase(os.path.normpath(folder_path.strip().strip('"')))


def _load_history() -> dict[str, list[str | None]]:
    if os.path.isfile(FOLDER_HISTORY_PATH):
        try:
            with open(FOLDER_HISTORY_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def _save_history(history: dict[str, list[str | None]]) -> None:
    os.makedirs(APP_DATA_DIR, exist_ok=True)
    with open(FOLDER_HISTORY_PATH, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=2)


def _notify_shell(folder_path: str) -> None:
    norm = os.path.normpath(folder_path)
    parent = os.path.dirname(norm)
    shell32.SHChangeNotify(SHCNE_UPDATEITEM, SHCNF_PATHW | SHCNF_FLUSH, norm, None)
    if parent and os.path.isdir(parent):
        shell32.SHChangeNotify(SHCNE_UPDATEDIR, SHCNF_PATHW | SHCNF_FLUSH, parent, None)
    try:
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        subprocess.run(["ie4uinit.exe", "-show"], startupinfo=si, capture_output=True, timeout=3)
    except Exception:
        pass


def _read_desktop_ini_lines(ini_path: str) -> list[str]:
    for enc in ("utf-16", "utf-8-sig", "cp1252"):
        try:
            with open(ini_path, "r", encoding=enc) as f:
                return f.read().splitlines()
        except UnicodeError:
            continue
    return []


def _get_current_folder_icon(folder_path: str) -> str | None:
    ini_path = os.path.join(folder_path, "desktop.ini")
    if not os.path.isfile(ini_path):
        return None
    for line in _read_desktop_ini_lines(ini_path):
        s = line.strip()
        if s.lower().startswith("iconresource="):
            val = s.split("=", 1)[1].strip()
            if "," in val:
                val = val.rsplit(",", 1)[0].strip()
            return val or None
        if s.lower().startswith("iconfile="):
            return s.split("=", 1)[1].strip() or None
    return None


def _collect_folder_samples(folder_path: str, max_items: int = 2) -> list[str]:
    """Collect up to max_items representative files (preferring images) from folder_path."""
    images: list[str] = []
    others: list[str] = []

    def _scan_dir(path: str) -> list[os.DirEntry]:
        try:
            return sorted(os.scandir(path), key=lambda e: e.name.lower())
        except OSError:
            return []

    subdirs: list[str] = []
    for entry in _scan_dir(folder_path):
        low = entry.name.lower()
        if low in ("desktop.ini", "thumbs.db") or entry.name.startswith("."):
            continue
        if entry.is_file():
            ext = os.path.splitext(low)[1]
            if ext in IMAGE_EXTS:
                images.append(entry.path)
            else:
                others.append(entry.path)
        elif entry.is_dir():
            subdirs.append(entry.path)

    if len(images) + len(others) < max_items:
        for sd in subdirs[:6]:
            for entry in _scan_dir(sd):
                low = entry.name.lower()
                if low in ("desktop.ini", "thumbs.db") or entry.name.startswith("."):
                    continue
                if entry.is_file():
                    ext = os.path.splitext(low)[1]
                    if ext in IMAGE_EXTS:
                        images.append(entry.path)
                    else:
                        others.append(entry.path)
                if len(images) >= max_items:
                    break
            if len(images) >= max_items:
                break

    return (images + others)[:max_items]


def _render_preview_card(file_path: str, card_size: tuple[int, int]) -> Image.Image:
    cw, ch = card_size
    card = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    draw = ImageDraw.Draw(card)
    pad = 4
    draw.rounded_rectangle(
        [0, 0, cw - 1, ch - 1],
        radius=8,
        fill=(248, 249, 251, 255),
        outline=(205, 210, 218, 255),
        width=2,
    )

    ext = os.path.splitext(file_path)[1].lower()
    if ext in IMAGE_EXTS:
        try:
            with Image.open(file_path) as im:
                im = ImageOps.exif_transpose(im).convert("RGBA")
                fitted = ImageOps.fit(im, (cw - pad * 2, ch - pad * 2), method=Image.Resampling.LANCZOS)
                card.paste(fitted, (pad, pad), fitted)
                return card
        except Exception:
            pass

    # Document / non-image miniature card
    bar_x0, bar_x1 = pad + 8, cw - pad - 8
    for i in range(4):
        y = pad + 14 + i * 16
        if y > ch - 28:
            break
        end_x = bar_x1 if i < 3 else int(bar_x0 + (bar_x1 - bar_x0) * 0.6)
        draw.line([(bar_x0, y), (end_x, y)], fill=(170, 178, 190, 255), width=5)

    tag = ext.lstrip(".").upper()[:4] or "FILE"
    draw.rounded_rectangle([bar_x0, ch - 26, bar_x0 + 44, ch - 10], radius=4, fill=(76, 139, 245, 255))
    draw.text((bar_x0 + 7, ch - 24), tag, fill=(255, 255, 255, 255))
    return card


def build_folder_ico(
    target_rgb: tuple[int, int, int],
    brightness: float = 1.0,
    saturation_scale: float = 1.0,
    target_rgb2: tuple[int, int, int] | None = None,
    gradient_mode: str = "solid",
    out_path: str | None = None,
    folder_path: str | None = None,
) -> str:
    """Generate a multi-size folder .ico (with live file previews if folder_path has files)."""
    samples = _collect_folder_samples(folder_path, max_items=2) if folder_path else []
    src_mun = IMAGERES_BACKUP if os.path.isfile(IMAGERES_BACKUP) else IMAGERES_PATH

    if out_path is None:
        os.makedirs(FOLDER_ICONS_DIR, exist_ok=True)
        if samples:
            f_hash = hashlib.sha1(_norm_key(folder_path or "").encode("utf-8")).hexdigest()[:8]
            c_key = f"{target_rgb}|{target_rgb2}|{gradient_mode}|{brightness:.3f}|{saturation_scale:.3f}"
            c_hash = hashlib.sha1(c_key.encode("utf-8")).hexdigest()[:8]
            ts = int(time.time() * 1000) % 1000000
            out_path = os.path.join(FOLDER_ICONS_DIR, f"ft_{f_hash}_{c_hash}_{ts}.ico")
        else:
            key = f"{target_rgb}|{target_rgb2}|{gradient_mode}|{brightness:.3f}|{saturation_scale:.3f}"
            digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]
            out_path = os.path.join(FOLDER_ICONS_DIR, f"ft_{digest}.ico")
    else:
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)

    if samples or not os.path.isfile(out_path):
        if samples:
            back = recolor_rgba_image(
                extract_preview_png(src_mun, 5),
                target_rgb,
                brightness=brightness,
                saturation_scale=saturation_scale,
                target_rgb2=target_rgb2,
                gradient_mode=gradient_mode,
            )
            front = recolor_rgba_image(
                extract_preview_png(src_mun, 6),
                target_rgb,
                brightness=brightness,
                saturation_scale=saturation_scale,
                target_rgb2=target_rgb2,
                gradient_mode=gradient_mode,
            )
            thumbs = Image.new("RGBA", back.size, (0, 0, 0, 0))
            if len(samples) == 1:
                c1 = _render_preview_card(samples[0], (140, 138))
                thumbs.paste(c1, (58, 56), c1)
            else:
                c1 = _render_preview_card(samples[0], (112, 132))
                c2 = _render_preview_card(samples[1], (114, 136))
                thumbs.paste(c1, (34, 64), c1)
                thumbs.paste(c2, (110, 52), c2)

            composed = Image.alpha_composite(back, thumbs)
            tinted = Image.alpha_composite(composed, front)
        else:
            base = extract_preview_png(src_mun, 3)
            tinted = recolor_rgba_image(
                base,
                target_rgb,
                brightness=brightness,
                saturation_scale=saturation_scale,
                target_rgb2=target_rgb2,
                gradient_mode=gradient_mode,
            )

        tinted.save(
            out_path,
            format="ICO",
            sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (24, 24), (16, 16)],
        )
    return out_path


def _parse_ini_sections(lines: list[str]) -> list[tuple[str | None, list[str]]]:
    sections: list[tuple[str | None, list[str]]] = []
    curr_name: str | None = None
    curr_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            sections.append((curr_name, curr_lines))
            curr_name = stripped[1:-1].strip()
            curr_lines = []
        else:
            curr_lines.append(line)
    sections.append((curr_name, curr_lines))
    return sections


def _write_desktop_ini(ini_path: str, sections: list[tuple[str | None, list[str]]]) -> None:
    out_lines: list[str] = []
    for name, body in sections:
        if name is not None:
            out_lines.append(f"[{name}]")
        out_lines.extend(body)
    if os.path.exists(ini_path):
        kernel32.SetFileAttributesW(ini_path, FILE_ATTRIBUTE_NORMAL)
    with open(ini_path, "w", encoding="utf-16") as f:
        f.write("\n".join(out_lines).rstrip() + "\n")
    kernel32.SetFileAttributesW(ini_path, FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_SYSTEM)


def _apply_ico_to_folder_raw(folder_path: str, ico_path: str) -> None:
    fcs = SHFOLDERCUSTOMSETTINGS()
    fcs.dwSize = ctypes.sizeof(SHFOLDERCUSTOMSETTINGS)
    fcs.dwMask = FCSM_ICONFILE
    fcs.pszIconFile = ico_path
    fcs.cchIconFile = 0
    fcs.iIconIndex = 0
    hr = shell32.SHGetSetFolderCustomSettings(ctypes.byref(fcs), folder_path, FCS_FORCEWRITE)

    if hr != 0:
        ini_path = os.path.join(folder_path, "desktop.ini")
        existing_lines = _read_desktop_ini_lines(ini_path) if os.path.isfile(ini_path) else []
        sections = _parse_ini_sections(existing_lines)

        new_sections: list[tuple[str | None, list[str]]] = []
        found_shell_info = False
        for sec_name, body in sections:
            if sec_name is not None and sec_name.lower() == ".shellclassinfo":
                found_shell_info = True
                filtered = [
                    ln
                    for ln in body
                    if ln.strip()
                    and not ln.strip().lower().startswith(("iconresource=", "iconfile=", "iconindex="))
                ]
                filtered.append(f"IconResource={ico_path},0")
                new_sections.append((sec_name, filtered))
            elif sec_name is not None or any(ln.strip() for ln in body):
                new_sections.append((sec_name, body))

        if not found_shell_info:
            new_sections.append((".ShellClassInfo", [f"IconResource={ico_path},0"]))

        _write_desktop_ini(ini_path, new_sections)

        attrs = kernel32.GetFileAttributesW(folder_path)
        if attrs != INVALID_FILE_ATTRIBUTES:
            kernel32.SetFileAttributesW(folder_path, attrs | FILE_ATTRIBUTE_READONLY)

    _notify_shell(folder_path)


def apply_color_to_folder(
    folder_path: str,
    target_rgb: tuple[int, int, int],
    brightness: float = 1.0,
    saturation_scale: float = 1.0,
    target_rgb2: tuple[int, int, int] | None = None,
    gradient_mode: str = "solid",
    record_history: bool = True,
) -> tuple[bool, str]:
    folder_path = os.path.normpath(folder_path.strip().strip('"'))
    if not folder_path or not os.path.isdir(folder_path):
        return False, f"Folder does not exist:\n{folder_path}"

    try:
        if record_history:
            prev_ico = _get_current_folder_icon(folder_path)
            history = _load_history()
            k = _norm_key(folder_path)
            stack = history.get(k, [])
            stack.append(prev_ico)
            history[k] = stack[-15:]
            _save_history(history)

        ico_path = build_folder_ico(
            target_rgb,
            brightness=brightness,
            saturation_scale=saturation_scale,
            target_rgb2=target_rgb2,
            gradient_mode=gradient_mode,
            folder_path=folder_path,
        )
        _apply_ico_to_folder_raw(folder_path, ico_path)
        return True, f"Updated folder color for:\n{folder_path}"
    except Exception as exc:
        return False, f"Failed to tint folder:\n{exc}"


def undo_folder_color(folder_path: str) -> tuple[bool, str]:
    folder_path = os.path.normpath(folder_path.strip().strip('"'))
    if not folder_path or not os.path.isdir(folder_path):
        return False, f"Folder does not exist:\n{folder_path}"

    try:
        history = _load_history()
        k = _norm_key(folder_path)
        stack = history.get(k, [])
        if not stack:
            return reset_folder_color(folder_path, clear_history=False)

        prev_ico = stack.pop()
        if stack:
            history[k] = stack
        else:
            history.pop(k, None)
        _save_history(history)

        if prev_ico and os.path.isfile(prev_ico):
            _apply_ico_to_folder_raw(folder_path, prev_ico)
            return True, f"Reverted previous color for:\n{folder_path}"
        return reset_folder_color(folder_path, clear_history=False)
    except Exception as exc:
        return False, f"Failed to undo folder color:\n{exc}"


def reset_folder_color(folder_path: str, clear_history: bool = True) -> tuple[bool, str]:
    folder_path = os.path.normpath(folder_path.strip().strip('"'))
    if not folder_path or not os.path.isdir(folder_path):
        return False, f"Folder does not exist:\n{folder_path}"

    try:
        if clear_history:
            history = _load_history()
            if _norm_key(folder_path) in history:
                history.pop(_norm_key(folder_path), None)
                _save_history(history)

        fcs = SHFOLDERCUSTOMSETTINGS()
        fcs.dwSize = ctypes.sizeof(SHFOLDERCUSTOMSETTINGS)
        fcs.dwMask = FCSM_ICONFILE
        fcs.pszIconFile = None
        fcs.cchIconFile = 0
        fcs.iIconIndex = 0
        shell32.SHGetSetFolderCustomSettings(ctypes.byref(fcs), folder_path, FCS_FORCEWRITE)

        ini_path = os.path.join(folder_path, "desktop.ini")
        if os.path.isfile(ini_path):
            sections = _parse_ini_sections(_read_desktop_ini_lines(ini_path))
            kept_sections: list[tuple[str | None, list[str]]] = []
            for sec_name, body in sections:
                if sec_name is not None and sec_name.lower() == ".shellclassinfo":
                    filtered = [
                        ln
                        for ln in body
                        if ln.strip()
                        and not ln.strip().lower().startswith(("iconresource=", "iconfile=", "iconindex="))
                    ]
                    if filtered:
                        kept_sections.append((sec_name, filtered))
                elif sec_name is not None or any(ln.strip() for ln in body):
                    kept_sections.append((sec_name, body))

            if any(sec_name is not None or any(ln.strip() for ln in body) for sec_name, body in kept_sections):
                _write_desktop_ini(ini_path, kept_sections)
            else:
                kernel32.SetFileAttributesW(ini_path, FILE_ATTRIBUTE_NORMAL)
                os.remove(ini_path)

        if not os.path.exists(ini_path):
            attrs = kernel32.GetFileAttributesW(folder_path)
            if attrs != INVALID_FILE_ATTRIBUTES and (attrs & FILE_ATTRIBUTE_READONLY):
                kernel32.SetFileAttributesW(folder_path, attrs & ~FILE_ATTRIBUTE_READONLY)

        _notify_shell(folder_path)
        return True, f"Reset folder icon to default for:\n{folder_path}"
    except Exception as exc:
        return False, f"Failed to reset folder:\n{exc}"


def _invocation_prefix() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    script = os.path.abspath(sys.argv[0])
    return f'"{sys.executable}" "{script}"'


def is_context_menu_installed() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, SHELL_MENU_KEY, 0, winreg.KEY_READ):
            return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def _delete_reg_tree(root_key, subkey: str) -> None:
    try:
        with winreg.OpenKey(root_key, subkey, 0, winreg.KEY_READ | winreg.KEY_WRITE) as key:
            while True:
                try:
                    child = winreg.EnumKey(key, 0)
                    _delete_reg_tree(root_key, f"{subkey}\\{child}")
                except OSError:
                    break
        winreg.DeleteKey(root_key, subkey)
    except FileNotFoundError:
        pass


def install_context_menu(app_ico_src: str) -> tuple[bool, str]:
    try:
        os.makedirs(MENU_ICONS_DIR, exist_ok=True)
        stable_app_ico = os.path.join(MENU_ICONS_DIR, "foldertint.ico")
        if os.path.isfile(app_ico_src):
            shutil.copy2(app_ico_src, stable_app_ico)

        prefix = _invocation_prefix()

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, SHELL_MENU_KEY) as k:
            winreg.SetValueEx(k, "MUIVerb", 0, winreg.REG_SZ, "FolderTint")
            if os.path.isfile(stable_app_ico):
                winreg.SetValueEx(k, "Icon", 0, winreg.REG_SZ, stable_app_ico)
            winreg.SetValueEx(
                k,
                "ExtendedSubCommandsKey",
                0,
                winreg.REG_SZ,
                r"Directory\ContextMenus\FolderTint",
            )

        item1 = f"{CONTEXT_MENU_KEY}\\shell\\01_custom"
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, item1) as k:
            winreg.SetValueEx(k, "MUIVerb", 0, winreg.REG_SZ, "Pick Custom Color / Gradient...")
            if os.path.isfile(stable_app_ico):
                winreg.SetValueEx(k, "Icon", 0, winreg.REG_SZ, stable_app_ico)
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, f"{item1}\\command") as k:
            winreg.SetValueEx(k, "", 0, winreg.REG_SZ, f'{prefix} --folder "%1"')

        for key_name, label, h1, h2, gmode, sep_before in QUICK_MENU_PRESETS:
            ico_file = os.path.join(MENU_ICONS_DIR, f"{key_name}.ico")
            build_folder_ico(
                _hex_to_rgb(h1),
                target_rgb2=_hex_to_rgb(h2) if h2 else None,
                gradient_mode=gmode,
                out_path=ico_file,
            )
            sub_path = f"{CONTEXT_MENU_KEY}\\shell\\{key_name}"
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, sub_path) as k:
                winreg.SetValueEx(k, "MUIVerb", 0, winreg.REG_SZ, label)
                winreg.SetValueEx(k, "Icon", 0, winreg.REG_SZ, ico_file)
                if sep_before:
                    winreg.SetValueEx(k, "CommandFlags", 0, winreg.REG_DWORD, 0x20)

            cmd = f'{prefix} --tint-folder "%1" --color "{h1}"'
            if h2:
                cmd += f' --color2 "{h2}" --gradient "{gmode}"'
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, f"{sub_path}\\command") as k:
                winreg.SetValueEx(k, "", 0, winreg.REG_SZ, cmd)

        undo_path = f"{CONTEXT_MENU_KEY}\\shell\\98_undo"
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, undo_path) as k:
            winreg.SetValueEx(k, "MUIVerb", 0, winreg.REG_SZ, "Undo This Folder")
            winreg.SetValueEx(k, "CommandFlags", 0, winreg.REG_DWORD, 0x20)
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, f"{undo_path}\\command") as k:
            winreg.SetValueEx(k, "", 0, winreg.REG_SZ, f'{prefix} --undo-folder "%1"')

        reset_path = f"{CONTEXT_MENU_KEY}\\shell\\99_reset"
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, reset_path) as k:
            winreg.SetValueEx(k, "MUIVerb", 0, winreg.REG_SZ, "Reset This Folder to Default")
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, f"{reset_path}\\command") as k:
            winreg.SetValueEx(k, "", 0, winreg.REG_SZ, f'{prefix} --reset-folder "%1"')

        return True, (
            "FolderTint added to the folder right-click menu!\n\n"
            "On Windows 11, right-click any folder and select 'Show more options' "
            "(or Shift+Right-Click) → FolderTint."
        )
    except Exception as exc:
        return False, f"Failed to add right-click menu:\n{exc}"


def uninstall_context_menu() -> tuple[bool, str]:
    try:
        _delete_reg_tree(winreg.HKEY_CURRENT_USER, SHELL_MENU_KEY)
        _delete_reg_tree(winreg.HKEY_CURRENT_USER, CONTEXT_MENU_KEY)
        return True, "FolderTint removed from the folder right-click menu."
    except Exception as exc:
        return False, f"Failed to remove right-click menu:\n{exc}"
