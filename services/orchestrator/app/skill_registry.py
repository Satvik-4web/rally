import importlib.util
import json
from pathlib import Path
from typing import Any

from app.config import settings


class SkillRegistry:
    """
    RALLY 3.0 Declarative Plugin Skills Registry.
    Each skill is a self-contained folder inside `services/orchestrator/skills/<skill_id>/`
    with:
    - `skill.json`: declares name, version, description, triggers/keywords, tools, permissions, risk_tier
    - `handler.py` (optional): implements `can_handle(objective)` and `execute(action, params, db)`
    Adding a new folder automatically extends RALLY without touching core files.
    """

    def __init__(self) -> None:
        self._skills: dict[str, dict[str, Any]] = {}
        self._handlers: dict[str, Any] = {}

    def discover_skills(self) -> list[dict[str, Any]]:
        skills_root = settings.skills_dir
        discovered: dict[str, dict[str, Any]] = {}
        handlers: dict[str, Any] = {}

        if skills_root.exists():
            for folder in sorted(skills_root.iterdir()):
                if not folder.is_dir():
                    continue
                manifest_path = folder / "skill.json"
                if not manifest_path.is_file():
                    continue
                try:
                    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                    skill_id = str(manifest.get("id") or folder.name)
                    manifest["id"] = skill_id
                    manifest["path"] = str(folder)
                    manifest["has_handler"] = (folder / "handler.py").is_file()
                    discovered[skill_id] = manifest

                    handler_path = folder / "handler.py"
                    if handler_path.is_file():
                        spec = importlib.util.spec_from_file_location(f"rally_skill_{skill_id}", str(handler_path))
                        if spec and spec.loader:
                            mod = importlib.util.module_from_spec(spec)
                            spec.loader.exec_module(mod)
                            handlers[skill_id] = mod
                except Exception as exc:
                    print(f"[SKILLS] Failed loading skill '{folder.name}': {exc}", flush=True)

        self._skills = discovered
        self._handlers = handlers
        return list(self._skills.values())

    def list_skills(self) -> list[dict[str, Any]]:
        if not self._skills:
            self.discover_skills()
        return list(self._skills.values())

    def get_handler(self, skill_id: str) -> Any | None:
        if not self._skills:
            self.discover_skills()
        return self._handlers.get(skill_id)

    def execute_skill(self, skill_id: str, action: str, params: dict[str, Any], db: Any = None) -> dict[str, Any]:
        handler = self.get_handler(skill_id)
        if not handler or not hasattr(handler, "execute"):
            raise ValueError(f"Skill '{skill_id}' has no executable handler.")
        return handler.execute(action, params, db)


skill_registry = SkillRegistry()
