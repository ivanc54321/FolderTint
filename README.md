# FolderTint

Recolor Windows 11 folders to any solid color or 2-color gradient while preserving native File Explorer live folder previews.

## Features

- **Global Windows 11 Folder Recoloring (with Live Previews):** Patches the folder icon layers (closed, open, backplate, frontplate, and selective-yellow non-empty folder) in `imageres.dll.mun` and `shell32.dll.mun` so File Explorer keeps rendering live file thumbnails.
- **Any Custom Color & 2-Color Gradients:** Choose presets, use the color picker, or enter any `#RRGGBB` hex code; supports diagonal, vertical, and horizontal 2-color gradients with brightness and saturation controls.
- **Individual Folder Tinting (with Real Previews):** Recolor any single folder instantly without Admin, compositing up to 2 real file thumbnails from the folder between the tinted backplate and frontplate.
- **Per-Folder Undo & Reset:** Undo individual folder color changes without affecting other folders, or reset back to default.
- **Right-Click Context Menu:** Optional per-user (`HKCU`) Explorer context menu for 1-click presets, custom color/gradient picker, per-folder undo, and reset.
- **Automatic Backup & Restore:** Keeps untouched backups of original `.mun` files in `%LOCALAPPDATA%\FolderTint\backups` for 1-click restoration.

## Download

Grab the latest standalone `FolderTint.exe` from the [Releases](../../releases) page.

## Build from Source

```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
.\.venv\Scripts\python.exe test_engine.py
.\.venv\Scripts\pyinstaller.exe --noconfirm --onefile --windowed --name FolderTint --icon "assets\foldertint.ico" --version-file "version_info.txt" --add-data "assets\foldertint.ico;assets" --add-data "assets\foldertint_logo.png;assets" app.py
```
