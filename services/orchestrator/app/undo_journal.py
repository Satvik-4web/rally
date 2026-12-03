import json
import shutil
from pathlib import Path
from typing import Any
from sqlalchemy.orm import Session
from app.models import UndoEntry, new_id


class UndoJournal:
    """
    Reversible journal for RALLY file and document operations.
    Every move, rename, zip, copy, or created document logs its inverse operation.
    """

    def record(
        self,
        db: Session,
        operation_type: str,
        description: str,
        source_path: str | None = None,
        dest_path: str | None = None,
        mission_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        entry = UndoEntry(
            id=new_id("und"),
            mission_id=mission_id,
            operation_type=operation_type,
            description=description,
            source_path=source_path,
            dest_path=dest_path,
            metadata_json=json.dumps(metadata or {}),
            undone=False,
        )
        db.add(entry)
        db.commit()
        return self.serialize(entry)

    def serialize(self, e: UndoEntry) -> dict[str, Any]:
        return {
            "id": e.id,
            "mission_id": e.mission_id,
            "operation_type": e.operation_type,
            "description": e.description,
            "source_path": e.source_path,
            "dest_path": e.dest_path,
            "metadata": json.loads(e.metadata_json or "{}"),
            "undone": e.undone,
            "created_at": e.created_at.isoformat() if e.created_at else None,
        }

    def list_entries(self, db: Session, limit: int = 50) -> list[dict[str, Any]]:
        rows = db.query(UndoEntry).order_by(UndoEntry.created_at.desc()).limit(limit).all()
        return [self.serialize(r) for r in rows]

    def undo_entry(self, db: Session, entry_id: str | None = None) -> dict[str, Any]:
        if entry_id:
            entry = db.query(UndoEntry).filter(UndoEntry.id == entry_id).first()
        else:
            entry = (
                db.query(UndoEntry)
                .filter(UndoEntry.undone.is_(False))
                .order_by(UndoEntry.created_at.desc())
                .first()
            )
        if not entry:
            return {"undone": False, "reason": "No reversible file operation found in the Undo Journal."}
        if entry.undone:
            return {"undone": False, "reason": f"Entry '{entry.description}' was already undone."}

        op = entry.operation_type
        src = Path(entry.source_path) if entry.source_path else None
        dst = Path(entry.dest_path) if entry.dest_path else None

        if op in {"move", "rename"}:
            if dst and dst.exists() and src:
                src.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(dst), str(src))
            else:
                return {"undone": False, "reason": f"Destination path no longer exists: {dst}"}

        elif op in {"copy", "zip", "create_document", "mkdir"}:
            if dst and dst.exists():
                if dst.is_dir():
                    shutil.rmtree(str(dst))
                else:
                    dst.unlink()
            else:
                return {"undone": False, "reason": f"Created path already removed: {dst}"}

        else:
            return {"undone": False, "reason": f"Operation '{op}' requires manual recovery (check Windows Recycle Bin)."}

        entry.undone = True
        db.commit()
        return {
            "undone": True,
            "entry": self.serialize(entry),
            "summary": f"Undid {op}: {entry.description}",
        }


undo_journal = UndoJournal()
