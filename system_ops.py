import ctypes
from ctypes import wintypes
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

from icon_engine import patch_mun_file

IMAGERES_PATH = r"C:\Windows\SystemResources\imageres.dll.mun"
SHELL32_PATH = r"C:\Windows\SystemResources\shell32.dll.mun"

IMAGERES_GROUPS = [3, 4, 5, 6, 162]
SHELL32_GROUPS = [4, 5]

APP_DATA_DIR = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "FolderTint")
BACKUP_DIR = os.path.join(APP_DATA_DIR, "backups")
STAGING_DIR = os.path.join(APP_DATA_DIR, "staging")
CONFIG_PATH = os.path.join(APP_DATA_DIR, "config.json")

IMAGERES_BACKUP = os.path.join(BACKUP_DIR, "imageres.dll.mun.original")
SHELL32_BACKUP = os.path.join(BACKUP_DIR, "shell32.dll.mun.original")

MOVEFILE_DELAY_UNTIL_REBOOT = 0x00000004
SEE_MASK_NOCLOSEPROCESS = 0x00000040
SW_HIDE = 0


class SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("fMask", wintypes.ULONG),
        ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR),
        ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", wintypes.LPCWSTR),
        ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD),
        ("hIconOrMonitor", wintypes.HANDLE),
        ("hProcess", wintypes.HANDLE),
    ]


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def has_backup() -> bool:
    return os.path.isfile(IMAGERES_BACKUP)


def ensure_original_backups() -> None:
    os.makedirs(BACKUP_DIR, exist_ok=True)
    if not os.path.isfile(IMAGERES_BACKUP) and os.path.isfile(IMAGERES_PATH):
        shutil.copy2(IMAGERES_PATH, IMAGERES_BACKUP)
    if not os.path.isfile(SHELL32_BACKUP) and os.path.isfile(SHELL32_PATH):
        shutil.copy2(SHELL32_PATH, SHELL32_BACKUP)


def load_config() -> dict:
    if os.path.isfile(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_config(data: dict) -> None:
    os.makedirs(APP_DATA_DIR, exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def _run_quiet(cmd: list[str]) -> subprocess.CompletedProcess:
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        startupinfo=startupinfo,
    )


def _take_ownership(path: str) -> None:
    parent_dir = os.path.dirname(path)
    for target in (parent_dir, path):
        res1 = _run_quiet(["takeown", "/f", target, "/a"])
        if res1.returncode != 0:
            raise OSError(f"takeown failed on {target}: {res1.stderr.strip() or res1.stdout.strip()}")
        res2 = _run_quiet(["icacls", target, "/grant", "*S-1-5-32-544:F"])
        if res2.returncode != 0:
            raise OSError(f"icacls failed on {target}: {res2.stderr.strip() or res2.stdout.strip()}")


def _swap_system_file(live_path: str, staged_path: str) -> str:
    old_path = live_path + ".foldertint.old"
    _take_ownership(live_path)

    if os.path.exists(old_path):
        try:
            os.remove(old_path)
        except OSError:
            old_path = f"{live_path}.foldertint.{int(time.time())}.old"

    os.rename(live_path, old_path)
    try:
        shutil.copy2(staged_path, live_path)
        _run_quiet(
            [
                "icacls",
                live_path,
                "/grant",
                "*S-1-5-18:RX",
                "/grant",
                "*S-1-5-32-545:RX",
                "/grant",
                "*S-1-15-2-1:RX",
                "/grant",
                "*S-1-15-2-2:RX",
                "/grant",
                "*S-1-5-32-544:F",
            ]
        )
    except Exception:
        if not os.path.exists(live_path) and os.path.exists(old_path):
            os.rename(old_path, live_path)
        raise
    return old_path


def _cleanup_old_files(old_paths: list[str]) -> None:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.MoveFileExW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
    kernel32.MoveFileExW.restype = wintypes.BOOL
    for p in old_paths:
        if os.path.exists(p):
            try:
                os.remove(p)
            except OSError:
                kernel32.MoveFileExW(p, None, MOVEFILE_DELAY_UNTIL_REBOOT)


def _restart_explorer_and_clear_cache() -> None:
    _run_quiet(["taskkill", "/f", "/im", "explorer.exe"])
    time.sleep(0.8)

    explorer_cache = os.path.join(
        os.environ.get("LOCALAPPDATA", ""),
        "Microsoft",
        "Windows",
        "Explorer",
    )
    for pattern in ("iconcache*.db", "thumbcache*.db"):
        for db_path in glob.glob(os.path.join(explorer_cache, pattern)):
            try:
                os.remove(db_path)
            except OSError:
                pass

    subprocess.Popen(["explorer.exe"])


def execute_apply(
    target_rgb: tuple[int, int, int],
    brightness: float = 1.0,
    saturation_scale: float = 1.0,
    include_shell32: bool = True,
    target_rgb2: tuple[int, int, int] | None = None,
    gradient_mode: str = "solid",
) -> tuple[bool, str]:
    try:
        ensure_original_backups()
        os.makedirs(STAGING_DIR, exist_ok=True)

        staged_imageres = os.path.join(STAGING_DIR, "imageres.dll.mun")
        patch_mun_file(
            IMAGERES_BACKUP,
            staged_imageres,
            IMAGERES_GROUPS,
            target_rgb,
            brightness=brightness,
            saturation_scale=saturation_scale,
            target_rgb2=target_rgb2,
            gradient_mode=gradient_mode,
        )

        old_paths = [_swap_system_file(IMAGERES_PATH, staged_imageres)]

        if include_shell32 and os.path.isfile(SHELL32_BACKUP):
            staged_shell32 = os.path.join(STAGING_DIR, "shell32.dll.mun")
            patch_mun_file(
                SHELL32_BACKUP,
                staged_shell32,
                SHELL32_GROUPS,
                target_rgb,
                brightness=brightness,
                saturation_scale=saturation_scale,
                target_rgb2=target_rgb2,
                gradient_mode=gradient_mode,
            )
            old_paths.append(_swap_system_file(SHELL32_PATH, staged_shell32))

        _restart_explorer_and_clear_cache()
        _cleanup_old_files(old_paths)

        save_config(
            {
                "target_rgb": list(target_rgb),
                "target_rgb2": list(target_rgb2) if target_rgb2 is not None else None,
                "gradient_mode": gradient_mode,
                "brightness": brightness,
                "saturation_scale": saturation_scale,
                "include_shell32": include_shell32,
                "applied_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
        )
        return True, "Folder color applied! File Explorer has been restarted with your new folder icons."
    except Exception as exc:
        return False, f"Failed to apply folder color:\n{exc}"


def execute_restore() -> tuple[bool, str]:
    try:
        if not os.path.isfile(IMAGERES_BACKUP):
            return False, "No original backup found yet. Apply a color first before restoring."

        old_paths = [_swap_system_file(IMAGERES_PATH, IMAGERES_BACKUP)]
        if os.path.isfile(SHELL32_BACKUP) and os.path.isfile(SHELL32_PATH):
            old_paths.append(_swap_system_file(SHELL32_PATH, SHELL32_BACKUP))

        _restart_explorer_and_clear_cache()
        _cleanup_old_files(old_paths)
        return True, "Original Windows folder icons restored!"
    except Exception as exc:
        return False, f"Failed to restore original icons:\n{exc}"


def run_elevated_worker(payload: dict) -> tuple[bool, str]:
    """Run apply/restore either directly (if already admin) or via UAC-elevated worker."""
    if is_admin():
        action = payload.get("action")
        if action == "apply":
            rgb2 = payload.get("target_rgb2")
            return execute_apply(
                tuple(payload["target_rgb"]),
                float(payload.get("brightness", 1.0)),
                float(payload.get("saturation_scale", 1.0)),
                bool(payload.get("include_shell32", True)),
                tuple(rgb2) if rgb2 else None,
                str(payload.get("gradient_mode", "solid")),
            )
        if action == "restore":
            return execute_restore()
        return False, f"Unknown action: {action}"

    os.makedirs(APP_DATA_DIR, exist_ok=True)
    fd_in, payload_path = tempfile.mkstemp(prefix="ft_req_", suffix=".json", dir=APP_DATA_DIR)
    os.close(fd_in)
    fd_out, result_path = tempfile.mkstemp(prefix="ft_res_", suffix=".json", dir=APP_DATA_DIR)
    os.close(fd_out)

    try:
        with open(payload_path, "w", encoding="utf-8") as f:
            json.dump(payload, f)

        if getattr(sys, "frozen", False):
            exe = sys.executable
            params = f'--worker "{payload_path}" "{result_path}"'
        else:
            exe = sys.executable
            script = os.path.abspath(sys.argv[0])
            params = f'"{script}" --worker "{payload_path}" "{result_path}"'

        sei = SHELLEXECUTEINFOW()
        sei.cbSize = ctypes.sizeof(SHELLEXECUTEINFOW)
        sei.fMask = SEE_MASK_NOCLOSEPROCESS
        sei.hwnd = None
        sei.lpVerb = "runas"
        sei.lpFile = exe
        sei.lpParameters = params
        sei.lpDirectory = os.path.dirname(exe)
        sei.nShow = SW_HIDE

        if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(sei)):
            return False, "Administrator permission was cancelled or denied."

        if sei.hProcess:
            ctypes.windll.kernel32.WaitForSingleObject(sei.hProcess, 0xFFFFFFFF)
            ctypes.windll.kernel32.CloseHandle(sei.hProcess)

        if os.path.isfile(result_path) and os.path.getsize(result_path) > 0:
            with open(result_path, "r", encoding="utf-8") as f:
                res = json.load(f)
            return bool(res.get("ok")), str(res.get("message", ""))
        return False, "Elevated worker exited without returning a result."
    finally:
        for tmp in (payload_path, result_path):
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
