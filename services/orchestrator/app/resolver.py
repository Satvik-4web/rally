from typing import Any
from sqlalchemy.orm import Session
from app.app_index import app_index
from app.memory_store import memory_store


class GoalResolver:
    """
    RALLY 3.0 Entity & Goal Resolver.
    Grounds vague English & Hinglish user goals into concrete local contacts,
    installed applications, music preferences, file queries, and coding prompts.
    """

    def resolve_goal(self, intent: str, raw_params: dict[str, Any], db: Session) -> dict[str, Any]:
        resolved = dict(raw_params)
        resolved["intent"] = intent
        resolved["requires_clarification"] = False
        resolved["clarification_question"] = None

        if intent in {"play_media", "youtube_search", "browser_search"}:
            self._resolve_media_goal(resolved, db)
        elif intent in {"send_message", "email_draft", "compose_email", "whatsapp_message", "slack_message"}:
            self._resolve_email_goal(resolved, db)
        elif intent in {"open_app", "launch_app", "focus_window"}:
            self._resolve_app_goal(resolved, db)
        elif intent in {"code_prompt", "antigravity_prompt", "agent_prompt"}:
            self._resolve_coding_prompt_goal(resolved, db)

        return resolved

    def _resolve_media_goal(self, params: dict[str, Any], db: Session) -> None:
        query = str(params.get("search_query") or params.get("query") or params.get("artist") or "").strip()
        query_low = query.lower()

        fav_songs = memory_store.get_preference(db, "favorite_songs", {})
        for artist, song in fav_songs.items():
            if artist.lower() in query_low:
                params["resolved_song"] = song
                params["resolved_artist"] = artist.title()
                if "song" not in query_low or query_low.endswith("song") or query_low == artist.lower() or "gaana" in query_low:
                    params["target_query"] = f"{artist.title()} {song}"
                else:
                    params["target_query"] = query
                return

        if "arijit" in query_low:
            params["resolved_artist"] = "Arijit Singh"
            params["resolved_song"] = "Tum Hi Ho"
            params["target_query"] = "Arijit Singh Tum Hi Ho"
        elif "weeknd" in query_low:
            params["resolved_artist"] = "The Weeknd"
            params["resolved_song"] = "Starboy"
            params["target_query"] = "The Weeknd Starboy"
        else:
            params["target_query"] = query or "Trending Music"

    def _resolve_email_goal(self, params: dict[str, Any], db: Session) -> None:
        raw_recipient = str(params.get("recipient") or params.get("contact") or "").strip()
        style = memory_store.get_style_profile(db)

        contacts = memory_store.find_contact(db, raw_recipient)
        if len(contacts) == 1:
            matched = contacts[0]
            params["resolved_recipient_name"] = matched["name"]
            params["resolved_recipient_email"] = matched.get("email") or f"{raw_recipient.lower()}@example.com"
            params["resolved_recipient_phone"] = matched.get("phone")
        elif len(contacts) > 1:
            # Prefer exact relationship / primary contact while exposing disambiguation options
            names = [c["name"] for c in contacts]
            matched = contacts[0]
            params["resolved_recipient_name"] = matched["name"]
            params["resolved_recipient_email"] = matched.get("email") or ""
            params["resolved_recipient_phone"] = matched.get("phone")
            params["ambiguous_contacts"] = names
            params["clarification_question"] = f"Multiple contacts match '{raw_recipient}': {', '.join(names)}. Defaulted to {matched['name']}."
        else:
            params["resolved_recipient_name"] = raw_recipient.title() if raw_recipient else "Colleague"
            params["resolved_recipient_email"] = (
                f"{raw_recipient.lower().replace(' ', '.')}@example.com" if raw_recipient else ""
            )

        message_topic = str(params.get("message") or params.get("topic") or "I'll be late today").strip()
        recipient_first = params["resolved_recipient_name"].split()[0]
        greeting = f"{style.get('greeting', 'Hi')} {recipient_first},"
        sign_off = style.get("sign_off", "Best,")
        sig_name = style.get("signature_name", "User")

        if "late" in message_topic.lower():
            subject = "Running a bit late today"
            body = (
                f"{greeting}\n\n"
                f"Just wanted to let you know that I'll be running a bit late today. "
                f"I'll join in shortly.\n\n"
                f"{sign_off}\n{sig_name}"
            )
        else:
            subject = f"Quick update: {message_topic[:36]}"
            body = f"{greeting}\n\n{message_topic}\n\n{sign_off}\n{sig_name}"

        params["resolved_subject"] = subject
        params["resolved_body"] = body

    def _resolve_app_goal(self, params: dict[str, Any], db: Session) -> None:
        raw_app = str(params.get("app_name") or params.get("target_name") or "").strip()
        aliases = memory_store.get_preference(db, "app_aliases", {})
        indexed = app_index.resolve_app(raw_app, custom_aliases=aliases)
        params["resolved_app_name"] = indexed["name"] if indexed else aliases.get(raw_app.lower(), raw_app)
        if indexed:
            params["resolved_app_entry"] = indexed

    def _resolve_coding_prompt_goal(self, params: dict[str, Any], db: Session) -> None:
        tech_stack = memory_store.get_preference(db, "default_coding_stack", "React 18 + TypeScript + Vite + Tailwind CSS")
        user_request = str(params.get("prompt") or params.get("topic") or "gaming website").strip()
        target_ide = str(params.get("target_agent") or "Antigravity")

        expanded_prompt = (
            f"Build a complete, responsive {user_request} using {tech_stack}. "
            f"Architect modular UI components, dark-first high-contrast design with smooth motion, "
            f"strict TypeScript interfaces, accessible keyboard navigation, and complete empty/loading/error states. "
            f"Verify all interactive flows end-to-end with tests and zero mock placeholders."
        )
        params["expanded_prompt"] = expanded_prompt
        params["target_agent"] = target_ide


goal_resolver = GoalResolver()
