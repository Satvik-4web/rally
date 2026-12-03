import difflib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any


COMMON_APP_ALIASES: dict[str, str] = {
    "code": "Visual Studio Code",
    "vscode": "Visual Studio Code",
    "vs code": "Visual Studio Code",
    "chrome": "Google Chrome",
    "browser": "Google Chrome",
    "edge": "Microsoft Edge",
    "msedge": "Microsoft Edge",
    "antigravity": "Antigravity",
    "calc": "Calculator",
    "explorer": "File Explorer",
    "files": "File Explorer",
    "notepad": "Notepad",
    "word": "Microsoft Word",
    "excel": "Microsoft Excel",
    "powerpoint": "Microsoft PowerPoint",
    "ppt": "Microsoft PowerPoint",
    "terminal": "Windows Terminal",
    "wt": "Windows Terminal",
    "cmd": "Command Prompt",
    "paint": "Paint",
    "whatsapp": "WhatsApp",
    "discord": "Discord",
    "slack": "Slack",
    "spotify": "Spotify",
    "vlc": "VLC media player",
    "obs": "OBS Studio",
    "steam": "Steam",
}


class UniversalAppIndex:
    """
    Indexes installed applications across Windows Start Menu shortcuts (.lnk),
    UWP/Store StartApps (`Get-StartApps`), Windows Registry App Paths, and PATH.
    """

    def __init__(self) -> None:
        self._apps: list[dict[str, str]] = []
        self._indexed = False

    def refresh(self) -> list[dict[str, str]]:
        discovered: dict[str, dict[str, str]] = {}

        def _add(name: str, launch_type: str, target: str) -> None:
            clean = name.strip()
            if not clean:
                return
            key = clean.lower()
            if key not in discovered:
                discovered[key] = {
                    "name": clean,
                    "name_lower": key,
                    "launch_type": launch_type,
                    "target": target,
                }

        if sys.platform == "win32":
            # 1. Start Menu .lnk shortcuts (User & All Users)
            start_dirs = [
                Path(os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Start Menu\Programs")),
                Path(os.path.expandvars(r"%PROGRAMDATA%\Microsoft\Windows\Start Menu\Programs")),
                Path(os.path.expandvars(r"%USERPROFILE%\Desktop")),
            ]
            for base_dir in start_dirs:
                if base_dir.exists():
                    for lnk in base_dir.rglob("*.lnk"):
                        if "uninstall" in lnk.stem.lower():
                            continue
                        _add(lnk.stem, "shortcut", str(lnk))

            # 2. Windows Registry App Paths
            try:
                import winreg
                for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                    try:
                        with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths") as root:
                            i = 0
                            while True:
                                try:
                                    sub_name = winreg.EnumKey(root, i)
                                    i += 1
                                    with winreg.OpenKey(root, sub_name) as sub:
                                        exe_val, _ = winreg.QueryValueEx(sub, "")
                                        if exe_val:
                                            clean_exe = str(exe_val).strip('"')
                                            _add(Path(sub_name).stem, "executable", clean_exe)
                                except OSError:
                                    break
                    except OSError:
                        continue
            except Exception:
                pass

            # 3. Windows StartApps (UWP + modern MSIX)
            try:
                proc = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"],
                    capture_output=True,
                    text=True,
                    timeout=8,
                    check=False,
                )
                if proc.stdout.strip():
                    data = json.loads(proc.stdout.strip())
                    if isinstance(data, dict):
                        data = [data]
                    for item in data:
                        if item.get("Name") and item.get("AppID"):
                            _add(str(item["Name"]), "uwp", str(item["AppID"]))
            except Exception:
                pass

        # 4. Built-in / Core executables
        for core_name, exe in [
            ("Notepad", "notepad.exe"),
            ("Calculator", "calc.exe"),
            ("File Explorer", "explorer.exe"),
            ("Paint", "mspaint.exe"),
            ("Google Chrome", "chrome.exe"),
            ("Microsoft Edge", "msedge.exe"),
            ("Visual Studio Code", "code"),
            ("Antigravity", "antigravity"),
            ("Spotify", "Spotify.exe"),
        ]:
            found = shutil.which(exe)
            if found or sys.platform != "win32":
                _add(core_name, "executable", found or exe)

        self._apps = sorted(discovered.values(), key=lambda a: a["name_lower"])
        self._indexed = True
        return self._apps

    def list_apps(self, limit: int = 250) -> list[dict[str, str]]:
        if not self._indexed:
            self.refresh()
        return self._apps[:limit]

    def resolve_app(self, query: str, custom_aliases: dict[str, str] | None = None) -> dict[str, str] | None:
        if not self._indexed:
            self.refresh()
        q = query.lower().strip().rstrip(".")
        aliases = dict(COMMON_APP_ALIASES)
        if custom_aliases:
            for k, v in custom_aliases.items():
                aliases[k.lower()] = v
        resolved_query = aliases.get(q, q).lower()

        # 1. Exact match
        for app in self._apps:
            if app["name_lower"] == resolved_query or app["name_lower"] == q:
                return app

        # 2. Substring prefix / contains match
        contains = [a for a in self._apps if resolved_query in a["name_lower"] or q in a["name_lower"]]
        if contains:
            contains.sort(key=lambda a: len(a["name_lower"]))
            return contains[0]

        # 3. Fuzzy difflib match
        names = [a["name_lower"] for a in self._apps]
        close = difflib.get_close_matches(resolved_query, names, n=1, cutoff=0.6)
        if close:
            return next((a for a in self._apps if a["name_lower"] == close[0]), None)

        return None


app_index = UniversalAppIndex()
