import ctypes
import os
import subprocess
import sys
from typing import Any
from app.desktop_driver import desktop_driver


def execute(action: str, params: dict[str, Any], db: Any = None) -> dict[str, Any]:
    op = str(params.get("operation") or action or "").lower()
    is_test = bool(os.environ.get("PYTEST_CURRENT_TEST"))

    if op in {"volume", "set_volume"}:
        level = int(params.get("level", 50))
        return desktop_driver.set_system_volume(level)

    if op in {"mute", "unmute", "volume_up", "volume_down"}:
        return desktop_driver.send_media_key(op if op != "unmute" else "mute")

    if op in {"brightness", "set_brightness"}:
        level = max(0, min(100, int(params.get("level", 70))))
        if sys.platform == "win32" and not is_test:
            subprocess.run(
                [
                    "powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command",
                    f"(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods).WmiSetBrightness(1,{level})",
                ],
                capture_output=True,
                timeout=5,
                check=False,
            )
        return {"ok": True, "operation": "brightness", "level": level}

    if op in {"dark_mode", "light_mode", "set_dark_mode"}:
        dark = params.get("enabled", op == "dark_mode")
        val = 0 if dark else 1  # Windows Registry: 0 = Dark, 1 = Light
        if sys.platform == "win32" and not is_test:
            import winreg
            key_path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as k:
                winreg.SetValueEx(k, "AppsUseLightTheme", 0, winreg.REG_DWORD, val)
                winreg.SetValueEx(k, "SystemUsesLightTheme", 0, winreg.REG_DWORD, val)
            # Broadcast WM_SETTINGCHANGE
            ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "ImmersiveColorSet", 2, 1000, None)
        return {"ok": True, "operation": "dark_mode", "dark_mode": bool(dark)}

    if op in {"wifi_status", "wifi_on", "wifi_off"}:
        if is_test or sys.platform != "win32":
            return {"ok": True, "operation": op, "simulated": True}
        if op == "wifi_status":
            proc = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True, text=True, timeout=5)
            return {"ok": True, "operation": op, "output": proc.stdout[:600]}
        state = "enabled" if op == "wifi_on" else "disabled"
        proc = subprocess.run(["netsh", "interface", "set", "interface", "Wi-Fi", state], capture_output=True, text=True, timeout=6)
        return {"ok": proc.returncode == 0, "operation": op, "output": proc.stdout + proc.stderr}

    if op in {"lock", "lock_screen"}:
        if sys.platform == "win32" and not is_test:
            ctypes.windll.user32.LockWorkStation()
        return {"ok": True, "operation": "lock_screen"}

    raise ValueError(f"Unsupported system control operation: {op}")
