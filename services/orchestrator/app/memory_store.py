import json
import re
from typing import Any, Optional
from sqlalchemy.orm import Session
from app.database import Base, engine
from app.models import Contact, CorrectionRecord, MemoryItem, new_id

DEFAULT_CONTACTS = [
    {
        "name": "Rohan Sharma",
        "email": "rohan.sharma@example.com",
        "phone": "+91 98765 43210",
        "relationship": "colleague",
        "aliases": ["rohan", "rohan sharma", "rohan colleague"],
    },
    {
        "name": "Rohan Mehta",
        "email": "rohan.mehta@example.com",
        "phone": "+91 91234 56789",
        "relationship": "friend",
        "aliases": ["rohan mehta", "rohan college"],
    },
    {
        "name": "Professor Roy",
        "email": "prof.roy@university.edu",
        "relationship": "professor",
        "aliases": ["professor", "prof roy", "prof"],
    },
]

DEFAULT_STYLE_PROFILE = {
    "greeting": "Hi",
    "sign_off": "Best,",
    "formality": "semi_formal",
    "tone": "concise and polite",
    "use_hinglish": True,
    "learned_from_samples": 0,
    "signature_name": "User",
}

DEFAULT_PREFERENCES = {
    "favorite_music_artists": ["Arijit Singh", "The Weeknd", "Coldplay"],
    "favorite_songs": {
        "arijit singh": "Tum Hi Ho",
        "the weeknd": "Starboy",
    },
    "default_coding_stack": "React 18 + TypeScript + Vite + Tailwind CSS",
    "default_browser": "chrome",
    "autonomy_mode": "balanced",  # "ask_first", "balanced", "autopilot"
    "app_aliases": {
        "code": "Visual Studio Code",
        "vscode": "Visual Studio Code",
        "chrome": "Google Chrome",
        "edge": "Microsoft Edge",
        "antigravity": "Antigravity",
    },
}


class MemoryStore:
    """
    RALLY 3.0 Local Memory & Personalization Store.
    Maintains contacts, writing style profiles (learned locally with user consent),
    app aliases, preferences, and corrections, with full view/edit/delete support.
    """

    def initialize_defaults(self, db: Session) -> None:
        try:
            Base.metadata.create_all(bind=engine)
            if db.query(Contact).count() == 0:
                for c in DEFAULT_CONTACTS:
                    db.add(
                        Contact(
                            id=new_id("cnt"),
                            name=c["name"],
                            email=c.get("email"),
                            phone=c.get("phone"),
                            relationship=c.get("relationship", "colleague"),
                            aliases_json=json.dumps(c.get("aliases", [])),
                        )
                    )
                db.commit()

            if db.query(MemoryItem).filter(MemoryItem.category == "style_profile").count() == 0:
                db.add(
                    MemoryItem(
                        id=new_id("mem"),
                        category="style_profile",
                        key="default",
                        value_json=json.dumps(DEFAULT_STYLE_PROFILE),
                    )
                )
                db.commit()

            if db.query(MemoryItem).filter(MemoryItem.category == "preference").count() == 0:
                for k, v in DEFAULT_PREFERENCES.items():
                    db.add(
                        MemoryItem(
                            id=new_id("mem"),
                            category="preference",
                            key=k,
                            value_json=json.dumps(v),
                        )
                    )
                db.commit()
        except Exception:
            db.rollback()

    # --- Contacts CRUD ---

    def list_contacts(self, db: Session) -> list[dict[str, Any]]:
        self.initialize_defaults(db)
        contacts = db.query(Contact).order_by(Contact.name.asc()).all()
        return [
            {
                "id": c.id,
                "name": c.name,
                "email": c.email,
                "phone": c.phone,
                "relationship": c.relationship,
                "aliases": json.loads(c.aliases_json or "[]"),
            }
            for c in contacts
        ]

    def find_contact(self, db: Session, query: str) -> list[dict[str, Any]]:
        self.initialize_defaults(db)
        q = query.lower().strip()
        if not q:
            return []
        all_contacts = self.list_contacts(db)
        exact_matches = []
        partial_matches = []
        for c in all_contacts:
            name_low = c["name"].lower()
            aliases = [a.lower() for a in c.get("aliases", [])]
            if q == name_low or q in aliases:
                exact_matches.append(c)
            elif q in name_low or any(q in a for a in aliases):
                partial_matches.append(c)
        return exact_matches if exact_matches else partial_matches

    def add_contact(
        self,
        db: Session,
        name: str,
        email: Optional[str] = None,
        phone: Optional[str] = None,
        relationship: str = "colleague",
        aliases: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        contact = Contact(
            id=new_id("cnt"),
            name=name,
            email=email,
            phone=phone,
            relationship=relationship,
            aliases_json=json.dumps(aliases or [name.lower()]),
        )
        db.add(contact)
        db.commit()
        return {
            "id": contact.id,
            "name": contact.name,
            "email": contact.email,
            "phone": contact.phone,
            "relationship": contact.relationship,
            "aliases": aliases or [name.lower()],
        }

    def update_contact(self, db: Session, contact_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        c = db.query(Contact).filter(Contact.id == contact_id).first()
        if not c:
            return None
        if "name" in updates and updates["name"]:
            c.name = updates["name"]
        if "email" in updates:
            c.email = updates["email"]
        if "phone" in updates:
            c.phone = updates["phone"]
        if "relationship" in updates and updates["relationship"]:
            c.relationship = updates["relationship"]
        if "aliases" in updates and isinstance(updates["aliases"], list):
            c.aliases_json = json.dumps(updates["aliases"])
        db.commit()
        return {
            "id": c.id,
            "name": c.name,
            "email": c.email,
            "phone": c.phone,
            "relationship": c.relationship,
            "aliases": json.loads(c.aliases_json or "[]"),
        }

    def delete_contact(self, db: Session, contact_id: str) -> bool:
        c = db.query(Contact).filter(Contact.id == contact_id).first()
        if not c:
            return False
        db.delete(c)
        db.commit()
        return True

    # --- Style Profile & Local Email Style Learning ---

    def get_style_profile(self, db: Session) -> dict[str, Any]:
        self.initialize_defaults(db)
        item = db.query(MemoryItem).filter(MemoryItem.category == "style_profile", MemoryItem.key == "default").first()
        if item:
            return json.loads(item.value_json)
        return dict(DEFAULT_STYLE_PROFILE)

    def set_style_profile(self, db: Session, profile: dict[str, Any]) -> dict[str, Any]:
        item = db.query(MemoryItem).filter(MemoryItem.category == "style_profile", MemoryItem.key == "default").first()
        if not item:
            item = MemoryItem(id=new_id("mem"), category="style_profile", key="default", value_json=json.dumps(profile))
            db.add(item)
        else:
            item.value_json = json.dumps(profile)
        db.commit()
        return profile

    def learn_style_from_samples(self, db: Session, sent_emails: list[str], consent_given: bool) -> dict[str, Any]:
        """Analyzes user-supplied sent mail locally (only when user consents) to extract writing style."""
        if not consent_given:
            raise PermissionError("Explicit user consent is required before analyzing sent emails.")
        if not sent_emails:
            raise ValueError("Provide at least one sample sent email.")

        current = self.get_style_profile(db)
        greetings = []
        sign_offs = []
        hinglish_hits = 0
        casual_hits = 0

        for mail in sent_emails:
            lines = [ln.strip() for ln in mail.strip().splitlines() if ln.strip()]
            if not lines:
                continue
            first = lines[0].lower()
            for g in ("hey", "hi", "hello", "dear", "yo"):
                if first.startswith(g):
                    greetings.append(g.title())
                    if g in {"hey", "yo"}:
                        casual_hits += 1
                    break
            for ln in reversed(lines[-3:]):
                low_ln = ln.lower()
                for s in ("cheers,", "thanks,", "regards,", "best,", "warm regards,", "thank you,"):
                    if s.rstrip(",") in low_ln:
                        sign_offs.append(s.title())
                        break
            if re.search(r"\b(yaar|bro|kar|bhai|kal|aaj|thoda|abhi)\b", mail.lower()):
                hinglish_hits += 1

        if greetings:
            current["greeting"] = max(set(greetings), key=greetings.count)
        if sign_offs:
            current["sign_off"] = max(set(sign_offs), key=sign_offs.count)
        current["formality"] = "casual" if casual_hits > len(sent_emails) / 2 else "semi_formal"
        current["use_hinglish"] = hinglish_hits > 0 or current.get("use_hinglish", True)
        current["learned_from_samples"] = current.get("learned_from_samples", 0) + len(sent_emails)
        return self.set_style_profile(db, current)

    # --- Generic Preferences CRUD ---

    def list_preferences(self, db: Session) -> dict[str, Any]:
        self.initialize_defaults(db)
        items = db.query(MemoryItem).filter(MemoryItem.category == "preference").all()
        return {item.key: json.loads(item.value_json) for item in items}

    def get_preference(self, db: Session, key: str, default: Any = None) -> Any:
        self.initialize_defaults(db)
        item = db.query(MemoryItem).filter(MemoryItem.category == "preference", MemoryItem.key == key).first()
        if item:
            return json.loads(item.value_json)
        return DEFAULT_PREFERENCES.get(key, default)

    def set_preference(self, db: Session, key: str, value: Any) -> None:
        item = db.query(MemoryItem).filter(MemoryItem.category == "preference", MemoryItem.key == key).first()
        if not item:
            item = MemoryItem(id=new_id("mem"), category="preference", key=key, value_json=json.dumps(value))
            db.add(item)
        else:
            item.value_json = json.dumps(value)
        db.commit()

    def delete_preference(self, db: Session, key: str) -> bool:
        item = db.query(MemoryItem).filter(MemoryItem.category == "preference", MemoryItem.key == key).first()
        if not item:
            return False
        db.delete(item)
        db.commit()
        return True

    # --- Autonomy Dial ---

    def get_autonomy_mode(self, db: Session) -> str:
        return self.get_preference(db, "autonomy_mode", "balanced")

    def set_autonomy_mode(self, db: Session, mode: str) -> str:
        if mode not in {"ask_first", "balanced", "autopilot"}:
            raise ValueError(f"Invalid autonomy mode '{mode}'. Choose ask_first, balanced, or autopilot.")
        self.set_preference(db, "autonomy_mode", mode)
        return mode

    # --- Corrections CRUD ---

    def record_correction(self, db: Session, original: str, corrected: str, tags: Optional[list[str]] = None) -> dict[str, Any]:
        cor = CorrectionRecord(
            id=new_id("cor"),
            original_intent=original,
            corrected_action=corrected,
            context_tags_json=json.dumps(tags or []),
        )
        db.add(cor)
        db.commit()
        return {
            "id": cor.id,
            "original_intent": cor.original_intent,
            "corrected_action": cor.corrected_action,
            "context_tags": tags or [],
            "created_at": cor.created_at.isoformat(),
        }

    def list_corrections(self, db: Session) -> list[dict[str, Any]]:
        rows = db.query(CorrectionRecord).order_by(CorrectionRecord.created_at.desc()).all()
        return [
            {
                "id": r.id,
                "original_intent": r.original_intent,
                "corrected_action": r.corrected_action,
                "context_tags": json.loads(r.context_tags_json or "[]"),
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
        ]

    def delete_correction(self, db: Session, correction_id: str) -> bool:
        row = db.query(CorrectionRecord).filter(CorrectionRecord.id == correction_id).first()
        if not row:
            return False
        db.delete(row)
        db.commit()
        return True


memory_store = MemoryStore()
