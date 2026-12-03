import asyncio
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.desktop_driver import desktop_driver
from app.events import event_bus
from app.models import Mission, ScheduledTask, new_id, utcnow


class AutomationScheduler:
    """
    RALLY 3.0 Background Scheduler & Event Trigger Engine.
    Supports:
    - Timers & Reminders ("remind me at 6", "timer 5 minutes")
    - Interval recurring tasks
    - Download-completion & folder triggers ("when the download finishes, open the folder")
    """

    def __init__(self) -> None:
        self._running = False
        self._task: asyncio.Task | None = None
        self._known_downloads: dict[str, float] = {}

    def create_task(
        self,
        db: Session,
        name: str,
        trigger_type: str,
        command_text: str,
        trigger_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        cfg = trigger_config or {}
        now = utcnow()
        next_run = None

        if trigger_type == "once":
            delay_sec = int(cfg.get("delay_seconds", 60))
            next_run = now + timedelta(seconds=max(1, delay_sec))
        elif trigger_type == "interval":
            interval_sec = int(cfg.get("interval_seconds", 300))
            next_run = now + timedelta(seconds=max(10, interval_sec))

        row = ScheduledTask(
            id=new_id("sch"),
            name=name,
            trigger_type=trigger_type,
            trigger_config_json=json.dumps(cfg),
            command_text=command_text,
            enabled=True,
            status="active",
            next_run_at=next_run,
        )
        db.add(row)
        db.commit()
        return self.serialize(row)

    def serialize(self, r: ScheduledTask) -> dict[str, Any]:
        return {
            "id": r.id,
            "name": r.name,
            "trigger_type": r.trigger_type,
            "trigger_config": json.loads(r.trigger_config_json or "{}"),
            "command_text": r.command_text,
            "enabled": r.enabled,
            "status": r.status,
            "next_run_at": r.next_run_at.isoformat() if r.next_run_at else None,
            "last_run_at": r.last_run_at.isoformat() if r.last_run_at else None,
            "last_result": r.last_result,
        }

    def list_tasks(self, db: Session) -> list[dict[str, Any]]:
        rows = db.query(ScheduledTask).order_by(ScheduledTask.created_at.desc()).all()
        return [self.serialize(r) for r in rows]

    def delete_task(self, db: Session, task_id: str) -> bool:
        row = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
        if not row:
            return False
        db.delete(row)
        db.commit()
        return True

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        try:
            loop = asyncio.get_running_loop()
            self._task = loop.create_task(self._tick_loop())
        except RuntimeError:
            pass

    def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            self._task = None

    def _detect_completed_download(self, watch_dir: Path) -> Path | None:
        if not watch_dir.exists():
            return None
        for p in watch_dir.iterdir():
            if not p.is_file():
                continue
            if p.suffix.lower() in {".crdownload", ".tmp", ".part"}:
                continue
            key = str(p.resolve())
            mtime = p.stat().st_mtime
            if key not in self._known_downloads:
                self._known_downloads[key] = mtime
                # Only trigger on newly created files modified in the last 30s
                if (datetime.now().timestamp() - mtime) < 30:
                    return p
        return None

    async def _tick_loop(self) -> None:
        downloads_dir = Path(os.path.expandvars(r"%USERPROFILE%\Downloads")) if os.name == "nt" else Path.home() / "Downloads"
        if downloads_dir.exists():
            for p in downloads_dir.iterdir():
                if p.is_file():
                    self._known_downloads[str(p.resolve())] = p.stat().st_mtime

        while self._running:
            await asyncio.sleep(5.0)
            try:
                now = utcnow()
                with SessionLocal() as db:
                    tasks = db.query(ScheduledTask).filter(ScheduledTask.enabled.is_(True), ScheduledTask.status == "active").all()
                    for t in tasks:
                        cfg = json.loads(t.trigger_config_json or "{}")
                        should_fire = False

                        if t.trigger_type in {"once", "interval"} and t.next_run_at:
                            target_dt = t.next_run_at if t.next_run_at.tzinfo else t.next_run_at.replace(tzinfo=timezone.utc)
                            if now >= target_dt:
                                should_fire = True
                        elif t.trigger_type == "download_complete":
                            watch = Path(cfg.get("watch_dir") or downloads_dir)
                            new_file = self._detect_completed_download(watch)
                            if new_file:
                                should_fire = True
                                t.last_result = f"Detected download: {new_file.name}"

                        if should_fire:
                            t.last_run_at = now
                            if t.trigger_type in {"once", "download_complete"}:
                                t.enabled = False
                                t.status = "completed"
                            elif t.trigger_type == "interval":
                                t.next_run_at = now + timedelta(seconds=max(10, int(cfg.get("interval_seconds", 300))))

                            event_bus.emit(
                                db,
                                "scheduler.triggered",
                                {"task_id": t.id, "name": t.name, "command_text": t.command_text},
                            )
                            db.commit()
                            # Execute scheduled mission / reminder
                            if t.command_text.lower().startswith("reminder:"):
                                desktop_driver.launch_app("explorer") if "folder" in t.command_text.lower() else None
                            else:
                                from app.voice_service import voice_service
                                await voice_service.process_utterance(t.command_text, force_awake=True)
            except asyncio.CancelledError:
                break
            except Exception:
                pass


scheduler = AutomationScheduler()
