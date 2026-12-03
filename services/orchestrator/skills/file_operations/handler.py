import ctypes
import os
import re
import shutil
import sys
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.undo_journal import undo_journal


def _send_to_recycle_bin(path: Path) -> dict[str, Any]:
    """Deletes file or directory to Windows Recycle Bin using SHFileOperationW (FOF_ALLOWUNDO)."""
    target = str(path.resolve())
    if not path.exists():
        return {"ok": False, "error": f"Path not found: {target}"}

    if sys.platform == "win32" and not os.environ.get("PYTEST_CURRENT_TEST"):
        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [
                ("hwnd", ctypes.c_void_p),
                ("wFunc", ctypes.c_uint),
                ("pFrom", ctypes.c_wchar_p),
                ("pTo", ctypes.c_wchar_p),
                ("fFlags", ctypes.c_ushort),
                ("fAnyOperationsAborted", ctypes.c_bool),
                ("hNameMappings", ctypes.c_void_p),
                ("lpszProgressTitle", ctypes.c_wchar_p),
            ]

        FO_DELETE = 3
        FOF_SILENT = 0x0004
        FOF_NOCONFIRMATION = 0x0010
        FOF_ALLOWUNDO = 0x0040
        op = SHFILEOPSTRUCTW()
        op.wFunc = FO_DELETE
        op.pFrom = target + "\0\0"
        op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT
        res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        if res != 0:
            raise OSError(f"SHFileOperationW recycle failed with code {res}")
        return {"ok": True, "recycled": True, "path": target}

    # Test / non-Windows fallback: move into local .rally_recycle_bin rather than permanent unlink
    bin_dir = path.parent / ".rally_recycle_bin"
    bin_dir.mkdir(exist_ok=True)
    dst = bin_dir / f"{int(time.time())}_{path.name}"
    shutil.move(str(path), str(dst))
    return {"ok": True, "recycled": True, "path": target, "recycle_bin_copy": str(dst)}


def search_files(query: str, search_roots: list[str] | None = None, limit: int = 20) -> dict[str, Any]:
    q_low = query.lower().strip()
    roots = [Path(r) for r in search_roots] if search_roots else [
        Path.home() / "Documents",
        Path.home() / "Downloads",
        Path.home() / "Desktop",
        Path.cwd(),
    ]

    # Parse date hint & extensions
    now = datetime.now(timezone.utc)
    min_mtime = None
    max_mtime = None
    if "last month" in q_low or "pichle mahine" in q_low:
        min_mtime = (now - timedelta(days=62)).timestamp()
        max_mtime = (now - timedelta(days=20)).timestamp()
    elif "this month" in q_low:
        min_mtime = (now - timedelta(days=31)).timestamp()
    elif "today" in q_low or "aaj" in q_low:
        min_mtime = (now - timedelta(days=1)).timestamp()

    ext_filter = None
    for ext in (".pdf", ".docx", ".xlsx", ".pptx", ".txt", ".md", ".zip", ".png", ".csv"):
        if ext.lstrip(".") in q_low.split() or ext in q_low:
            ext_filter = ext
            break

    stop_words = {"find", "the", "file", "files", "from", "last", "month", "this", "today", "a", "an", "dhoondo", "pdf", "document"}
    keywords = [w for w in re.findall(r"[a-zA-Z0-9_\-]+", q_low) if w not in stop_words and len(w) > 1]

    matches: list[dict[str, Any]] = []
    seen: set[str] = set()
    for root in roots:
        if not root.exists() or not root.is_dir():
            continue
        try:
            for item in root.rglob("*"):
                if any(part in {"node_modules", ".git", ".venv", "__pycache__"} for part in item.parts):
                    continue
                if not item.is_file():
                    continue
                resolved = str(item.resolve())
                if resolved in seen:
                    continue
                if ext_filter and item.suffix.lower() != ext_filter:
                    continue
                st = item.stat()
                if min_mtime and st.st_mtime < min_mtime:
                    continue
                if max_mtime and st.st_mtime > max_mtime:
                    continue

                name_low = item.name.lower()
                score = sum(2 for kw in keywords if kw in name_low)
                if score == 0 and item.suffix.lower() in {".txt", ".md", ".csv", ".json"} and st.st_size < 150_000:
                    try:
                        txt = item.read_text(encoding="utf-8", errors="ignore").lower()
                        score = sum(1 for kw in keywords if kw in txt)
                    except Exception:
                        pass

                if score > 0 or (not keywords and ext_filter):
                    seen.add(resolved)
                    matches.append({
                        "name": item.name,
                        "path": resolved,
                        "size_bytes": st.st_size,
                        "modified": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
                        "score": score,
                    })
                    if len(matches) >= limit * 2:
                        break
        except Exception:
            continue

    matches.sort(key=lambda m: (m["score"], m["modified"]), reverse=True)
    return {"ok": True, "query": query, "count": len(matches[:limit]), "results": matches[:limit]}


def execute(action: str, params: dict[str, Any], db: Any = None) -> dict[str, Any]:
    op = str(params.get("operation") or action or "search").lower()
    mission_id = params.get("mission_id")

    if op in {"search", "search_files", "find"}:
        return search_files(str(params.get("query", "")), params.get("roots"))

    if op in {"move", "move_file"}:
        src = Path(params["source_path"]).resolve()
        dst = Path(params["dest_path"]).resolve()
        if not src.exists():
            raise FileNotFoundError(f"Source file not found: {src}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        if db is not None:
            undo_journal.record(db, "move", f"Moved {src.name} -> {dst}", str(src), str(dst), mission_id=mission_id)
        return {"ok": True, "operation": "move", "source_path": str(src), "dest_path": str(dst)}

    if op in {"rename", "rename_file"}:
        src = Path(params["source_path"]).resolve()
        new_name = str(params["new_name"])
        dst = src.with_name(new_name)
        if not src.exists():
            raise FileNotFoundError(f"Source file not found: {src}")
        src.rename(dst)
        if db is not None:
            undo_journal.record(db, "rename", f"Renamed {src.name} -> {dst.name}", str(src), str(dst), mission_id=mission_id)
        return {"ok": True, "operation": "rename", "source_path": str(src), "dest_path": str(dst)}

    if op in {"zip", "zip_files"}:
        src = Path(params["source_path"]).resolve()
        dst = Path(params.get("dest_path") or f"{src}.zip").resolve()
        with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zf:
            if src.is_dir():
                for p in src.rglob("*"):
                    if p.is_file():
                        zf.write(p, p.relative_to(src.parent))
            elif src.is_file():
                zf.write(src, src.name)
            else:
                raise FileNotFoundError(f"Path not found to zip: {src}")
        if db is not None:
            undo_journal.record(db, "zip", f"Created archive {dst.name}", str(src), str(dst), mission_id=mission_id)
        return {"ok": True, "operation": "zip", "dest_path": str(dst)}

    if op in {"delete", "recycle", "recycle_file"}:
        target = Path(params.get("source_path") or params.get("path")).resolve()
        res = _send_to_recycle_bin(target)
        if db is not None:
            undo_journal.record(db, "recycle", f"Recycled {target.name}", str(target), res.get("recycle_bin_copy"), mission_id=mission_id)
        return res

    if op == "undo":
        if db is None:
            return {"ok": False, "error": "Database session unavailable for undo"}
        res = undo_journal.undo_entry(db, params.get("entry_id"))
        return {"ok": bool(res.get("undone")), **res}

    raise ValueError(f"Unsupported file operation: {op}")
