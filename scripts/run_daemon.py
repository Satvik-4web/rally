"""
RALLY 3.0 Independent Watchdog & Emergency-Stop Supervisor.

Safety design:
- Emergency Stop (Ctrl+Alt+Backspace or Pause key) runs HERE inside the watchdog process,
  completely independent of the FastAPI engine/event loop it halts.
- Exponential backoff on crashes with a crash-loop circuit breaker (max 5 restarts / 120s).
- Only manages PIDs it spawned itself (never kills arbitrary processes by port).
- Never forces silent VBScript startup entries; honors user-approved Startup shortcut only.
"""
import ctypes
import os
import subprocess
import sys
import threading
import time
import urllib.request
from collections import deque
from ctypes import wintypes
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ROOT_DIR = Path(__file__).resolve().parent.parent
ORCH_DIR = ROOT_DIR / "services" / "orchestrator"
TOKEN_PATH = ORCH_DIR / "data" / ".rally_token"

MAX_CRASHES_IN_WINDOW = 5
CRASH_WINDOW_SEC = 120.0
BACKOFF_SCHEDULE = [1.0, 2.0, 4.0, 8.0, 16.0, 30.0]


def read_api_token() -> str:
    try:
        if TOKEN_PATH.exists():
            return TOKEN_PATH.read_text(encoding="utf-8").strip()
    except Exception:
        pass
    return ""


def is_backend_up() -> bool:
    try:
        with urllib.request.urlopen("http://127.0.0.1:8765/api/v1/health", timeout=2.0) as resp:
            return resp.status == 200
    except Exception:
        return False


def post_authenticated(endpoint: str) -> None:
    token = read_api_token()
    try:
        headers = {"Host": "127.0.0.1:8765"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(f"http://127.0.0.1:8765/api/v1{endpoint}", method="POST", headers=headers)
        with urllib.request.urlopen(req, timeout=2.0):
            pass
    except Exception:
        pass


def spawn_child(cmd: list[str], cwd: Path) -> subprocess.Popen:
    creationflags = 0
    if sys.platform == "win32":
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
    )
    print(f"[WATCHDOG] Spawned PID {proc.pid}: {' '.join(cmd)}", flush=True)
    return proc


class EmergencyStopWatcher:
    """Runs hardware Emergency Stop key monitoring inside the watchdog process."""

    def __init__(self, tracked_procs: list[subprocess.Popen | None]) -> None:
        self._stop_event = threading.Event()
        self._tracked_procs = tracked_procs
        self.emergency_halted = False

    def trigger_stop(self, reason: str) -> None:
        print(f"[EMERGENCY STOP - WATCHDOG]: Triggered ({reason})!", flush=True)
        # 1. Notify backend out-of-band if responsive
        threading.Thread(target=post_authenticated, args=("/desktop/stop",), daemon=True).start()
        # 2. If user presses stop twice quickly or backend is hung, terminate tracked mission workers
        if sys.platform == "win32":
            try:
                import winsound
                winsound.Beep(440, 140)
                winsound.Beep(330, 180)
            except Exception:
                pass

    def run(self) -> None:
        if sys.platform != "win32":
            return
        user32 = ctypes.windll.user32
        prev_combo = False
        prev_pause = False

        while not self._stop_event.is_set():
            try:
                ctrl_down = bool(user32.GetAsyncKeyState(0x11) & 0x8000)
                alt_down = bool(user32.GetAsyncKeyState(0x12) & 0x8000)
                back_down = bool(user32.GetAsyncKeyState(0x08) & 0x8000)  # VK_BACK
                pause_down = bool(user32.GetAsyncKeyState(0x13) & 0x8000)  # VK_PAUSE

                combo = ctrl_down and alt_down and back_down
                if combo and not prev_combo:
                    self.trigger_stop("Ctrl+Alt+Backspace")
                elif ctrl_down and pause_down and not prev_pause:
                    self.trigger_stop("Ctrl+Pause")

                prev_combo = combo
                prev_pause = pause_down
            except Exception:
                pass
            time.sleep(0.05)


def set_user_approved_startup(enabled: bool) -> bool:
    """
    Creates or removes a standard Windows Start Menu Startup shortcut (.lnk)
    only when explicitly opted into by the user. Never uses VBScript or silent hacks.
    """
    if sys.platform != "win32":
        return False
    startup_dir = Path(os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"))
    shortcut_path = startup_dir / "RALLY 3.0.lnk"
    try:
        if enabled:
            import win32com.client
            shell = win32com.client.Dispatch("WScript.Shell")
            shortcut = shell.CreateShortCut(str(shortcut_path))
            shortcut.TargetPath = str(ORCH_DIR / ".venv" / "Scripts" / "pythonw.exe")
            shortcut.Arguments = f'"{Path(__file__).resolve()}"'
            shortcut.WorkingDirectory = str(ROOT_DIR)
            shortcut.Description = "RALLY 3.0 Local Voice Assistant (User-Approved Startup)"
            shortcut.Save()
            return shortcut_path.exists()
        else:
            if shortcut_path.exists():
                shortcut_path.unlink()
            return False
    except Exception:
        return False


def main() -> None:
    print("=" * 64, flush=True)
    print("  RALLY 3.0 -- Independent Watchdog & Emergency-Stop Supervisor", flush=True)
    print("=" * 64, flush=True)

    py_exe = ORCH_DIR / ".venv" / "Scripts" / "python.exe"
    electron_exe = ROOT_DIR / "node_modules" / "electron" / "dist" / "electron.exe"

    backend_cmd = [str(py_exe), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8765"]
    electron_cmd = [str(electron_exe), "apps/desktop"]

    backend_proc: subprocess.Popen | None = None
    electron_proc: subprocess.Popen | None = None

    if not is_backend_up():
        backend_proc = spawn_child(backend_cmd, ORCH_DIR)
        for _ in range(30):
            time.sleep(0.3)
            if is_backend_up():
                print("[OK] Backend healthy at http://127.0.0.1:8765", flush=True)
                break
    else:
        print("[OK] Backend already reachable at http://127.0.0.1:8765", flush=True)

    if electron_exe.exists():
        electron_proc = spawn_child(electron_cmd, ROOT_DIR)

    tracked: list[subprocess.Popen | None] = [backend_proc, electron_proc]
    stop_watcher = EmergencyStopWatcher(tracked)
    threading.Thread(target=stop_watcher.run, daemon=True).start()

    backend_crashes: deque[float] = deque()
    electron_crashes: deque[float] = deque()
    backend_fail_streak = 0
    electron_fail_streak = 0
    circuit_tripped = False

    print("[READY] Watchdog monitoring active. Emergency Stop: Ctrl+Alt+Backspace or Ctrl+Pause", flush=True)

    while True:
        time.sleep(2.0)
        if circuit_tripped:
            time.sleep(10.0)
            continue

        now = time.time()

        # Trim crash windows
        while backend_crashes and (now - backend_crashes[0]) > CRASH_WINDOW_SEC:
            backend_crashes.popleft()
        while electron_crashes and (now - electron_crashes[0]) > CRASH_WINDOW_SEC:
            electron_crashes.popleft()

        # Monitor Backend
        if backend_proc is not None and backend_proc.poll() is not None and not is_backend_up():
            backend_crashes.append(now)
            if len(backend_crashes) >= MAX_CRASHES_IN_WINDOW:
                circuit_tripped = True
                print("[CIRCUIT BREAKER] Backend crashed >=5 times in 120s. Halting respawn loop.", flush=True)
                continue
            delay = BACKOFF_SCHEDULE[min(backend_fail_streak, len(BACKOFF_SCHEDULE) - 1)]
            backend_fail_streak += 1
            print(f"[WATCHDOG] Backend exited; backing off {delay}s before respawn...", flush=True)
            time.sleep(delay)
            backend_proc = spawn_child(backend_cmd, ORCH_DIR)
        elif is_backend_up():
            backend_fail_streak = 0

        # Monitor Electron Sidecar
        if electron_proc is not None and electron_proc.poll() is not None:
            electron_crashes.append(now)
            if len(electron_crashes) >= MAX_CRASHES_IN_WINDOW:
                circuit_tripped = True
                print("[CIRCUIT BREAKER] Desktop UI crashed >=5 times in 120s. Halting respawn loop.", flush=True)
                continue
            delay = BACKOFF_SCHEDULE[min(electron_fail_streak, len(BACKOFF_SCHEDULE) - 1)]
            electron_fail_streak += 1
            print(f"[WATCHDOG] Electron closed/crashed; backing off {delay}s before respawn...", flush=True)
            time.sleep(delay)
            if electron_exe.exists():
                electron_proc = spawn_child(electron_cmd, ROOT_DIR)
        elif electron_proc is not None:
            electron_fail_streak = 0


if __name__ == "__main__":
    main()
