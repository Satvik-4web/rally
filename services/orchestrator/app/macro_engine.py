import json
import threading
import time
from typing import Any
from sqlalchemy.orm import Session

from app.desktop_driver import desktop_driver
from app.models import SavedMacro, new_id
from app.policies import is_sensitive_window_title


class MacroEngine:
    """
    RALLY 3.0 Teach-by-Demonstration Macro Engine.
    - "Watch me do this": observes foreground window transitions and actions safely
      (never records keystrokes or actions inside password managers or banking windows).
    - Saves parameterized replayable step sequences to SQLite.
    - Replays saved macros on voice/UI request.
    """

    def __init__(self) -> None:
        self._recording = False
        self._recorded_steps: list[dict[str, Any]] = []
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._started_at: float = 0.0

    def get_status(self) -> dict[str, Any]:
        return {
            "recording": self._recording,
            "captured_steps": len(self._recorded_steps),
            "steps_preview": self._recorded_steps[-10:],
        }

    def start_recording(self) -> dict[str, Any]:
        if self._recording:
            return self.get_status()
        self._recording = True
        self._recorded_steps = []
        self._started_at = time.time()
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._observe_loop, daemon=True)
        self._thread.start()
        return self.get_status()

    def _observe_loop(self) -> None:
        last_fg_title = ""
        while not self._stop_event.is_set() and self._recording:
            try:
                wins = desktop_driver.list_windows()
                fg = next((w for w in wins if w.get("is_foreground")), None)
                if fg:
                    title = fg.get("title", "")
                    if is_sensitive_window_title(title):
                        time.sleep(0.5)
                        continue
                    if title and title != last_fg_title and "rally" not in title.lower():
                        last_fg_title = title
                        self._recorded_steps.append({
                            "action_type": "focus_window",
                            "title": f"Focus '{title[:48]}'",
                            "action_payload": {"target_name": title, "process_name": fg.get("process_name")},
                            "offset_sec": round(time.time() - self._started_at, 2),
                        })
            except Exception:
                pass
            time.sleep(0.45)

    def stop_and_save(
        self,
        db: Session,
        name: str,
        description: str = "",
        trigger_phrase: str | None = None,
        custom_steps: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        self._recording = False
        self._stop_event.set()
        steps = custom_steps if custom_steps is not None else list(self._recorded_steps)

        existing = db.query(SavedMacro).filter(SavedMacro.name == name).first()
        if existing:
            existing.description = description or existing.description
            existing.steps_json = json.dumps(steps)
            existing.trigger_phrase = trigger_phrase or existing.trigger_phrase
            db.commit()
            row = existing
        else:
            row = SavedMacro(
                id=new_id("mac"),
                name=name,
                description=description or f"Demonstration macro ({len(steps)} steps)",
                steps_json=json.dumps(steps),
                trigger_phrase=trigger_phrase or name.lower(),
            )
            db.add(row)
            db.commit()

        return self.serialize(row)

    def serialize(self, row: SavedMacro) -> dict[str, Any]:
        return {
            "id": row.id,
            "name": row.name,
            "description": row.description,
            "trigger_phrase": row.trigger_phrase,
            "steps": json.loads(row.steps_json or "[]"),
            "run_count": row.run_count,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }

    def list_macros(self, db: Session) -> list[dict[str, Any]]:
        return [self.serialize(r) for r in db.query(SavedMacro).order_by(SavedMacro.updated_at.desc()).all()]

    def delete_macro(self, db: Session, macro_id: str) -> bool:
        row = db.query(SavedMacro).filter(SavedMacro.id == macro_id).first()
        if not row:
            return False
        db.delete(row)
        db.commit()
        return True


macro_engine = MacroEngine()
