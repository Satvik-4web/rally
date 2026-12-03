import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote_plus
import httpx

from app.config import settings
from app.schemas import MissionCreateRequest, MissionPlanSchema, StepPlanSpec


class QuotaExhaustedError(RuntimeError):
    pass


class PaidProviderBlockedError(PermissionError):
    pass


@dataclass
class ProviderHealth:
    provider_id: str
    display_name: str
    model_name: str
    billing_mode: str
    authenticated: bool
    available: bool
    rate_limited: bool
    leaves_machine: bool
    status_message: str


KNOWN_SITES: dict[str, tuple[str, str]] = {
    "youtube": ("https://www.youtube.com", "youtube"),
    "google": ("https://www.google.com", "google"),
    "gmail": ("https://mail.google.com", "gmail"),
    "github": ("https://github.com", "github"),
    "stackoverflow": ("https://stackoverflow.com", "stack overflow"),
    "wikipedia": ("https://www.wikipedia.org", "wikipedia"),
    "chatgpt": ("https://chatgpt.com", "chatgpt"),
    "reddit": ("https://www.reddit.com", "reddit"),
    "instagram": ("https://www.instagram.com", "instagram"),
    "whatsapp web": ("https://web.whatsapp.com", "whatsapp"),
    "slack": ("https://app.slack.com", "slack"),
}


def parse_spotify_intent(objective: str) -> dict[str, str | bool | None]:
    cleaned = objective.strip()
    obj_low = cleaned.lower()
    if "spotify" not in obj_low:
        return {"matched": False}

    should_play = bool(re.search(r"\b(play|listen|search|find|put\s+on|chalao|bajao)\b", obj_low))
    query: str | None = None
    patterns = [
        r"(?:play|search|find|listen\s+to)\s+(?:for\s+)?(?:a\s+song\s+)?['\"]?(.+?)['\"]?\s+(?:on|in)\s+spotify\b",
        r"spotify.*?(?:and\s+)?(?:play|search|find|listen\s+to|chalao)\s+(?:for\s+)?['\"]?(.+?)['\"]?$",
    ]
    for pat in patterns:
        m = re.search(pat, cleaned, re.IGNORECASE)
        if m:
            candidate = re.sub(r"\s+(?:and\s+stop|on\s+spotify|please)\.?$", "", m.group(1), flags=re.IGNORECASE).strip(" .,'\"")
            if candidate and candidate.lower() not in {"spotify", "music", "a song", "song", "it"}:
                query = candidate
                break

    return {"matched": True, "query": query, "should_play": should_play}


def parse_youtube_or_web_search(objective: str) -> dict[str, str | bool | None]:
    cleaned = objective.strip()
    obj_low = cleaned.lower()

    is_yt = bool(re.search(r"\b(youtube|yt)\b", obj_low))
    is_google = bool(re.search(r"\bgoogle\b", obj_low)) and not is_yt and "google chrome" not in obj_low
    should_play = bool(re.search(r"\b(play|watch|listen|chalao|bajao)\b", obj_low))
    browser = "edge" if "in edge" in obj_low or "on edge" in obj_low else "chrome"

    query: str | None = None
    patterns = [
        r"(?:search|find|look\s+up|look\s+for|play|watch|listen\s+to)\s+(?:for\s+)?(?:a\s+song\s+)?(?:called\s+|named\s+)?['\"]?(.+?)['\"]?\s+(?:on|in|at|pe)\s+(?:youtube|yt|google)\b",
        r"\b(?:youtube|yt|google)\b.*?(?:search|find|look\s+up|play|watch|pe|par)\s+(?:for\s+)?(?:a\s+song\s+)?['\"]?(.+?)['\"]?$",
        r"\b(?:on|in|pe)\s+(?:youtube|yt|google)\s+(?:search|find|play)\s+(?:for\s+)?['\"]?(.+?)['\"]?$",
        r"(?:search|find|play)\s+(?:for\s+)?['\"]?(.+?)['\"]?$",
    ]

    if is_yt or is_google:
        for pat in patterns:
            m = re.search(pat, cleaned, re.IGNORECASE)
            if m:
                candidate = re.sub(r"^(?:on\s+|in\s+|pe\s+)?(?:youtube|yt|google)\s+(?:for\s+)?", "", m.group(1).strip(), flags=re.IGNORECASE).strip()
                candidate = re.sub(
                    r"\s+(?:and\s+stop|and\s+play\s+it|and\s+click\s+it|on\s+youtube|on\s+yt|in\s+chrome|in\s+edge|chalao|please)\.?$",
                    "",
                    candidate,
                    flags=re.IGNORECASE,
                ).strip(" .,'\"")
                if candidate and candidate.lower() not in {"youtube", "yt", "google", "a song", "song"}:
                    query = candidate
                    break

    if is_yt:
        if query:
            encoded = quote_plus(query)
            return {
                "matched": True,
                "site": "YouTube",
                "url": f"https://www.youtube.com/results?search_query={encoded}",
                "query": query,
                "keyword": query.split()[0].lower(),
                "should_play": should_play,
                "browser": browser,
            }
        return {
            "matched": True,
            "site": "YouTube",
            "url": "https://www.youtube.com",
            "query": None,
            "keyword": "youtube",
            "should_play": False,
            "browser": browser,
        }

    if is_google and query:
        encoded = quote_plus(query)
        return {
            "matched": True,
            "site": "Google",
            "url": f"https://www.google.com/search?q={encoded}",
            "query": query,
            "keyword": query.split()[0].lower(),
            "should_play": False,
            "browser": browser,
        }

    return {"matched": False}


def parse_generic_app_open_intent(objective: str) -> dict[str, str | None]:
    cleaned = objective.strip()
    m = re.match(
        r"^(?:please\s+)?(?:open|launch|start|activate|focus|switch\s+to|run|kholo)\s+(?:my\s+|the\s+)?([a-zA-Z0-9 _\-]+?)(?:\s+and\s+(?:write|type)\s+(.+?))?(?:\s+and\s+stop)?[.!]*$",
        cleaned,
        re.IGNORECASE,
    )
    if not m:
        # Hinglish suffix form: "Chrome kholo", "Spotify chalao"
        mh = re.match(r"^([a-zA-Z0-9 _\-]+?)\s+(?:kholo|khol\s+do|chalao)[.!]*$", cleaned, re.IGNORECASE)
        if mh:
            return {"app_name": mh.group(1).strip(" .,'\""), "type_text": None}
        return {"app_name": None, "type_text": None}

    app_name = m.group(1).strip(" .,'\"")
    text_to_type = m.group(2).strip(" .,'\"") if m.group(2) else None
    if text_to_type:
        text_to_type = re.sub(r"\s*do\s+not\s+save.*$", "", text_to_type, flags=re.IGNORECASE).strip(" .,'\"")
    return {"app_name": app_name, "type_text": text_to_type}


def parse_email_intent(objective: str) -> dict[str, Any]:
    cleaned = objective.strip()
    low = cleaned.lower()
    channel = "whatsapp" if "whatsapp" in low else ("slack" if "slack" in low else "gmail")

    patterns = [
        r"^(?:please\s+)?(?:mail|email|whatsapp|slack|message|send\s+(?:an?\s+)?(?:email|message)\s+to|draft\s+(?:an?\s+)?(?:email|message)\s+to)\s+([a-zA-Z0-9 _\-]+?)(?:\s+(?:that|saying|about|ki)\s+(.+?))?[.!]?$",
        r"^([a-zA-Z0-9 _\-]+?)\s+ko\s+(?:mail|email|whatsapp|message)\s+(?:karo|bhejo|likho|draft\s+karo)(?:\s+(?:ki|that)\s+(.+?))?[.!]?$",
    ]
    for pat in patterns:
        m = re.match(pat, cleaned, re.IGNORECASE)
        if m:
            recipient = m.group(1).strip(" .,'\"")
            message = m.group(2).strip(" .,'\"") if m.group(2) else "I will follow up shortly."
            return {"matched": True, "recipient": recipient, "message": message, "channel": channel}
    return {"matched": False}


def parse_antigravity_prompt_intent(objective: str) -> dict[str, Any]:
    cleaned = objective.strip()
    obj_low = cleaned.lower()
    if ("antigravity" in obj_low or "vs code" in obj_low or "vscode" in obj_low) and (
        "prompt" in obj_low or "write" in obj_low or "make" in obj_low or "paste" in obj_low
    ):
        target_app = "code" if ("vs code" in obj_low or "vscode" in obj_low) else "antigravity"
        m = re.search(
            r"(?:prompt\s+(?:for|to\s+make|about)\s+|write\s+(?:a\s+)?prompt\s+(?:for|to\s+make|about)?\s*)(.+?)$",
            cleaned,
            re.IGNORECASE,
        )
        topic = m.group(1).strip(" .,'\"") if m else "gaming website"
        return {"matched": True, "topic": topic, "target_app": target_app}
    return {"matched": False}


def extract_target_url_and_keyword(objective: str) -> tuple[str | None, str | None]:
    obj_low = objective.lower()
    explicit_url = re.search(r"(https?://[^\s,]+)", objective, re.IGNORECASE)
    if explicit_url:
        url = explicit_url.group(1).rstrip(".")
        domain = re.sub(r"^https?://(www\.)?", "", url).split("/")[0].split(".")[0]
        return url, domain.lower()

    for site_key, (url, kw) in KNOWN_SITES.items():
        if site_key in obj_low:
            return url, kw

    domain_match = re.search(r"\b([a-zA-Z0-9-]+\.(com|org|io|dev|net|ai))\b", obj_low)
    if domain_match:
        dom = domain_match.group(1)
        return f"https://{dom}", dom.split(".")[0]
    return None, None


class ZeroCostModelRouter:
    def __init__(self) -> None:
        self._rate_limited_providers: set[str] = set()
        self._registry: dict[str, dict[str, Any]] = {
            "deterministic_local": {
                "display_name": "RALLY 3.0 Universal Skill & Goal Planner (100% Local)",
                "model_name": "rally-universal-planner-v3",
                "billing_mode": "local",
                "leaves_machine": False,
            },
            "ollama": {
                "display_name": "Ollama Local 7B Instruct Runtime",
                "model_name": settings.RALLY_MODEL_NAME,
                "billing_mode": "local",
                "leaves_machine": False,
            },
            "gemini_free": {
                "display_name": "Gemini Free Quota (Optional — Leaves Machine, OFF by Default)",
                "model_name": settings.RALLY_CLOUD_MODEL_NAME,
                "billing_mode": "free_quota",
                "leaves_machine": True,
            },
            "paid_cloud_example": {
                "display_name": "Commercial Paid Cloud API",
                "model_name": "paid-frontier-v1",
                "billing_mode": "paid_api",
                "leaves_machine": True,
            },
        }

    def mark_rate_limited(self, provider_id: str) -> None:
        self._rate_limited_providers.add(provider_id)

    def clear_rate_limit(self, provider_id: str) -> None:
        self._rate_limited_providers.discard(provider_id)

    def assert_cost_policy(self, provider_id: str) -> None:
        info = self._registry.get(provider_id)
        if not info:
            raise PaidProviderBlockedError(f"Unknown model provider '{provider_id}' blocked.")
        billing = info["billing_mode"]
        if settings.RALLY_SPEND_MODE == "zero_cost_only" and billing not in {"local", "free_quota"}:
            raise PaidProviderBlockedError(f"Provider '{provider_id}' ({billing}) disabled in zero_cost_only mode.")
        if info.get("leaves_machine") and not settings.RALLY_ALLOW_CLOUD_MODELS:
            raise PaidProviderBlockedError(f"Cloud provider '{provider_id}' leaves machine and is OFF by default.")
        if provider_id in self._rate_limited_providers:
            raise QuotaExhaustedError(f"Free quota for '{provider_id}' exhausted.")

    async def list_providers_health(self) -> list[ProviderHealth]:
        results: list[ProviderHealth] = []
        for pid, meta in self._registry.items():
            rate_limited = pid in self._rate_limited_providers
            billing = meta["billing_mode"]
            leaves = bool(meta["leaves_machine"])
            allowed = ((billing in {"local", "free_quota"}) or settings.RALLY_SPEND_MODE != "zero_cost_only") and (
                not leaves or settings.RALLY_ALLOW_CLOUD_MODELS
            )
            if pid == "ollama":
                avail = False
                msg = f"Ollama not detected at {settings.RALLY_MODEL_BASE_URL}"
                try:
                    async with httpx.AsyncClient(timeout=0.8) as client:
                        resp = await client.get(f"{settings.RALLY_MODEL_BASE_URL}/api/tags")
                        if resp.status_code == 200:
                            avail = True
                            msg = "Connected to local Ollama daemon"
                except Exception:
                    pass
                results.append(ProviderHealth(pid, meta["display_name"], meta["model_name"], billing, True, avail and not rate_limited, rate_limited, False, msg))
            else:
                results.append(
                    ProviderHealth(
                        pid,
                        meta["display_name"],
                        meta["model_name"],
                        billing,
                        True,
                        allowed and not rate_limited,
                        rate_limited,
                        leaves,
                        "Ready (Local)" if (allowed and not leaves) else ("Opt-in enabled (Leaves Machine)" if allowed else "Disabled by privacy/zero-cost policy"),
                    )
                )
        return results

    async def _try_ollama_plan(self, req: MissionCreateRequest) -> MissionPlanSchema | None:
        """Calls local Ollama 7B instruct model with JSON-schema constrained output when selected."""
        if settings.RALLY_MODEL_PROVIDER != "ollama":
            return None
        schema = MissionPlanSchema.model_json_schema()
        prompt = (
            "Convert the user's Windows laptop request into a RALLY 3.0 JSON plan matching the schema. "
            "Prefer direct routes (launch_app, open_url, compose_email_draft, system_control, file_operation, create_document).\n"
            f"Objective: {req.objective}"
        )
        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                resp = await client.post(
                    f"{settings.RALLY_MODEL_BASE_URL}/api/chat",
                    json={
                        "model": settings.RALLY_MODEL_NAME,
                        "messages": [{"role": "user", "content": prompt}],
                        "format": schema,
                        "stream": False,
                    },
                )
                if resp.status_code == 200:
                    content = resp.json().get("message", {}).get("content", "")
                    if content:
                        return MissionPlanSchema.model_validate_json(content)
        except Exception:
            pass
        return None

    async def generate_plan(self, req: MissionCreateRequest, active_provider: str | None = None) -> MissionPlanSchema:
        provider_id = active_provider or settings.RALLY_MODEL_PROVIDER
        self.assert_cost_policy(provider_id)
        obj = req.objective.strip()
        obj_lower = obj.lower()

        # 0. Undo file operation
        if any(w in obj_lower for w in ("undo last file", "undo file", "undo that")) and len(obj_lower.split()) <= 6:
            return MissionPlanSchema(
                title="Undo Last File Operation",
                mission_type="desktop",
                success_criteria=["Last reversible file operation reverted via Undo Journal"],
                constraints=["Preserve filesystem integrity"],
                steps=[
                    StepPlanSpec(
                        title="Revert latest Undo Journal entry",
                        description="Restore moved, renamed, or generated file from Undo Journal.",
                        action_type="file_operation",
                        action_payload={"operation": "undo"},
                        risk_tier=1,
                    )
                ],
            )

        # 1. System Controls (volume, brightness, dark mode, wifi, lock, media keys)
        vol_match = re.search(r"(?:set\s+)?volume\s+(?:to\s+)?(\d{1,3})", obj_lower)
        if vol_match or any(w in obj_lower for w in ("volume up", "volume down", "mute", "unmute", "media next", "media pause")):
            if vol_match:
                lvl = max(0, min(100, int(vol_match.group(1))))
                return MissionPlanSchema(
                    title=f"Set System Volume to {lvl}%",
                    mission_type="desktop",
                    success_criteria=[f"System volume calibrated to {lvl}%"],
                    constraints=["Windows Core Audio"],
                    steps=[StepPlanSpec(title=f"Set Windows speaker volume to {lvl}%", description="Adjust master volume.", action_type="system_control", action_payload={"operation": "volume", "level": lvl}, risk_tier=1)],
                )
            if "media next" in obj_lower:
                return MissionPlanSchema(title="Next Track", mission_type="desktop", success_criteria=["Next track triggered"], constraints=[], steps=[StepPlanSpec(title="Skip to next track", description="Send VK_MEDIA_NEXT_TRACK.", action_type="media_control", action_payload={"command": "next"}, risk_tier=1)])
            if "media pause" in obj_lower:
                return MissionPlanSchema(title="Pause Media", mission_type="desktop", success_criteria=["Media paused"], constraints=[], steps=[StepPlanSpec(title="Toggle Play/Pause", description="Send VK_MEDIA_PLAY_PAUSE.", action_type="media_control", action_payload={"command": "play_pause"}, risk_tier=1)])
            op = "mute" if "mute" in obj_lower else ("volume_up" if "up" in obj_lower else "volume_down")
            return MissionPlanSchema(title=f"Audio Control: {op}", mission_type="desktop", success_criteria=[f"Audio {op} executed"], constraints=[], steps=[StepPlanSpec(title=f"Execute {op}", description="Send hardware audio command.", action_type="system_control", action_payload={"operation": op}, risk_tier=1)])

        bright_match = re.search(r"brightness\s+(?:to\s+)?(\d{1,3})", obj_lower)
        if bright_match:
            lvl = max(0, min(100, int(bright_match.group(1))))
            return MissionPlanSchema(title=f"Set Brightness to {lvl}%", mission_type="desktop", success_criteria=["Brightness adjusted"], constraints=[], steps=[StepPlanSpec(title=f"Set screen brightness to {lvl}%", description="Apply WMI brightness.", action_type="system_control", action_payload={"operation": "brightness", "level": lvl}, risk_tier=1)])

        if "dark mode" in obj_lower or "light mode" in obj_lower:
            dark = "dark mode" in obj_lower
            return MissionPlanSchema(title="Toggle Windows Theme", mission_type="desktop", success_criteria=["Windows theme updated"], constraints=[], steps=[StepPlanSpec(title=f"Enable {'Dark' if dark else 'Light'} Mode", description="Update Windows Personalize theme.", action_type="system_control", action_payload={"operation": "dark_mode", "enabled": dark}, risk_tier=1)])

        if "lock screen" in obj_lower or "lock laptop" in obj_lower or "lock computer" in obj_lower:
            return MissionPlanSchema(title="Lock Windows Workstation", mission_type="desktop", success_criteria=["Workstation locked"], constraints=[], steps=[StepPlanSpec(title="Lock Workstation", description="Requires confirmation before locking.", action_type="system_control", action_payload={"operation": "lock"}, risk_tier=2, requires_approval=True)])

        # 2. Timers, Reminders & Download Triggers
        if any(w in obj_lower for w in ("remind me", "timer", "when the download finishes", "when download finishes")):
            if "download" in obj_lower:
                return MissionPlanSchema(
                    title="Trigger on Download Completion",
                    mission_type="desktop",
                    success_criteria=["Download-watch automation registered"],
                    constraints=[],
                    steps=[StepPlanSpec(title="Register download completion trigger", description="Watch ~/Downloads for finished download and open folder.", action_type="schedule_task", action_payload={"name": "Open folder on download finish", "trigger_type": "download_complete", "command_text": "open file explorer"}, risk_tier=1)],
                )
            mins_m = re.search(r"(\d+)\s*(?:min|minute|minutes)", obj_lower)
            delay_s = int(mins_m.group(1)) * 60 if mins_m else 300
            return MissionPlanSchema(
                title=f"Reminder: {obj[:40]}",
                mission_type="desktop",
                success_criteria=["Reminder scheduled cleanly"],
                constraints=[],
                steps=[StepPlanSpec(title="Schedule local reminder", description=obj, action_type="schedule_task", action_payload={"name": obj[:60], "trigger_type": "once", "trigger_config": {"delay_seconds": delay_s}, "command_text": f"reminder:{obj}"}, risk_tier=1)],
            )

        # 3. Document Creation (Word, Excel, PowerPoint)
        if any(w in obj_lower for w in ("word doc", "docx", "excel", "xlsx", "powerpoint", "pptx", "presentation", "spreadsheet")) and any(w in obj_lower for w in ("create", "make", "generate", "banao")):
            dtype = "xlsx" if ("excel" in obj_lower or "xlsx" in obj_lower or "spreadsheet" in obj_lower) else ("pptx" if ("powerpoint" in obj_lower or "pptx" in obj_lower or "presentation" in obj_lower) else "docx")
            return MissionPlanSchema(
                title=f"Create {dtype.upper()} Document",
                mission_type="desktop",
                success_criteria=[f"{dtype.upper()} saved on disk and logged to Undo Journal"],
                constraints=[],
                steps=[StepPlanSpec(title=f"Generate {dtype.upper()} document", description=obj, action_type="create_document", action_payload={"doc_type": dtype, "title": obj[:40], "topic": obj}, risk_tier=1)],
            )

        # 4. File Search / Delete (Recycle Bin) / Zip
        if any(w in obj_lower for w in ("find the ", "find my ", "search files", "dhoondo")) and any(w in obj_lower for w in ("pdf", "invoice", "file", "doc", "folder")):
            return MissionPlanSchema(
                title=f"Semantic File Search: {obj[:40]}",
                mission_type="desktop",
                success_criteria=["Matching local files located"],
                constraints=["Read-only workspace scan"],
                steps=[StepPlanSpec(title="Search local files semantically", description=obj, action_type="search_files", action_payload={"query": obj}, risk_tier=0)],
            )

        # 5. Dev Workflow: Run tests & explain / Git diff / Branch
        if any(w in obj_lower for w in ("run my tests", "run tests", "tests failed", "why they failed", "git diff", "show diff")):
            op = "git_diff" if "diff" in obj_lower else "run_tests"
            return MissionPlanSchema(
                title=f"Dev Workflow: {op}",
                mission_type="build",
                success_criteria=["Executed workspace command and summarized result"],
                constraints=["Read-only unless branch specified"],
                steps=[StepPlanSpec(title=f"Run {op} in workspace", description=obj, action_type="skill_execute", action_payload={"skill_id": "dev_workflow", "operation": op, "workspace_path": req.workspace_path or "."}, risk_tier=1)],
            )

        # 6. Antigravity / VS Code Prompt Workflow
        ag_intent = parse_antigravity_prompt_intent(obj)
        if ag_intent.get("matched"):
            from app.database import SessionLocal
            from app.resolver import goal_resolver
            with SessionLocal() as db_session:
                res_goal = goal_resolver.resolve_goal("code_prompt", {"topic": ag_intent["topic"], "target_agent": ag_intent["target_app"]}, db_session)
            expanded_prompt = res_goal.get("expanded_prompt", f"Build a modern {ag_intent['topic']} using React 18, TypeScript, and Tailwind CSS.")
            submit_now = "submit" in obj_lower or "enter" in obj_lower
            return MissionPlanSchema(
                title=req.title or f"{ag_intent['target_app'].title()}: {ag_intent['topic']}",
                mission_type="desktop",
                success_criteria=["IDE active in foreground", "Expanded prompt pasted cleanly", "Verification recorded"],
                constraints=["Preserve user clipboard"],
                steps=[
                    StepPlanSpec(title=f"Launch or focus {ag_intent['target_app']}", description="Activate target coding tool.", action_type="launch_app", action_payload={"app_id": ag_intent["target_app"]}, risk_tier=1),
                    StepPlanSpec(title="Inject expanded prompt via clipboard", description="Paste prompt safely via UIA/clipboard.", action_type="type_text", action_payload={"text": expanded_prompt, "method": "clipboard_paste", "target_app": ag_intent["target_app"], "submit_enter": submit_now}, risk_tier=1),
                    StepPlanSpec(title="Capture verification screenshot", description="Record proof of prompt delivery.", assigned_role="Verifier", action_type="capture_screenshot", action_payload={"scope": "full"}, risk_tier=0),
                ],
            )

        # 7. Email / WhatsApp / Slack Draft & Send-on-Confirm Workflow
        mail_intent = parse_email_intent(obj)
        if mail_intent.get("matched") or (("email" in obj_lower or "gmail" in obj_lower) and ("draft" in obj_lower or "send" in obj_lower or "reply" in obj_lower)):
            from app.database import SessionLocal
            from app.resolver import goal_resolver
            rec_raw = mail_intent.get("recipient") if mail_intent.get("matched") else "Rohan"
            msg_raw = mail_intent.get("message") if mail_intent.get("matched") else obj
            channel = mail_intent.get("channel", "gmail")
            with SessionLocal() as db_session:
                res_goal = goal_resolver.resolve_goal("send_message", {"recipient": rec_raw, "message": msg_raw}, db_session)

            rec_name = res_goal.get("resolved_recipient_name", rec_raw)
            rec_email = res_goal.get("resolved_recipient_email", "rohan.sharma@example.com")
            subject = res_goal.get("resolved_subject", "Running a bit late today")
            body = res_goal.get("resolved_body", "")

            return MissionPlanSchema(
                title=req.title or f"{channel.title()} Draft: {rec_name} ({subject})",
                mission_type="browser",
                success_criteria=[f"Draft prepared for {rec_name}", "Halted for Tier 2 explicit approval showing exact payload"],
                constraints=["Draft, don't send without approval", "Write in user's style profile"],
                steps=[
                    StepPlanSpec(title="Observe desktop state before drafting", description="Check active browser windows.", action_type="read_ui_tree", action_payload={}, risk_tier=0),
                    StepPlanSpec(
                        title=f"Open {channel.title()} draft for {rec_name} ({rec_email})",
                        description="Prepare message draft matching user's style profile.",
                        action_type="compose_email_draft",
                        action_payload={"channel": channel, "recipient": rec_email, "phone": res_goal.get("resolved_recipient_phone"), "subject": subject, "body": body, "compose_draft": True},
                        risk_tier=1,
                    ),
                    StepPlanSpec(
                        title=f"Send {channel.title()} message to {rec_name} ({rec_email})",
                        description="Transmit drafted message externally (Requires explicit approval).",
                        action_type="send_external_message",
                        action_payload={"channel": channel, "recipient": rec_email, "recipient_name": rec_name, "subject": subject, "body": body},
                        risk_tier=2,
                        requires_approval=True,
                    ),
                    StepPlanSpec(title="Capture verification screenshot of draft", description="Capture visual proof.", assigned_role="Verifier", action_type="capture_screenshot", action_payload={"scope": "full"}, risk_tier=0),
                ],
            )

        # 8. Spotify Desktop App Control
        sp_intent = parse_spotify_intent(obj)
        if sp_intent.get("matched"):
            sp_query = sp_intent.get("query")
            return MissionPlanSchema(
                title=req.title or (f"Spotify: {sp_query}" if sp_query else "Open Spotify Desktop App"),
                mission_type="desktop",
                success_criteria=["Spotify opened and focused", "Evidence recorded"],
                constraints=["Local desktop execution"],
                steps=[
                    StepPlanSpec(title="Observe desktop state", description="Check running windows.", action_type="read_ui_tree", action_payload={}, risk_tier=0),
                    StepPlanSpec(title="Open & Focus Spotify" + (f" ({sp_query})" if sp_query else ""), description="Activate Spotify and queue query via URI.", action_type="launch_app", action_payload={"app_id": "spotify", "spotify_control": True, "query": sp_query, "should_play": bool(sp_intent.get("should_play"))}, risk_tier=1),
                    StepPlanSpec(title="Capture verification screenshot of Spotify", description="Verify foreground window.", assigned_role="Verifier", action_type="capture_screenshot", action_payload={"scope": "full"}, risk_tier=0),
                ],
            )

        # 9. YouTube / Google Search & Direct Watch Playback
        yt_search = parse_youtube_or_web_search(obj)
        if yt_search.get("matched"):
            from app.database import SessionLocal
            from app.resolver import goal_resolver
            from app.desktop_driver import desktop_driver
            query_str = yt_search["query"]
            final_query = query_str
            if query_str:
                with SessionLocal() as db_session:
                    res_goal = goal_resolver.resolve_goal("play_media", {"query": query_str}, db_session)
                    if res_goal.get("target_query"):
                        final_query = res_goal["target_query"]

            should_play = bool(yt_search["should_play"])
            browser = str(yt_search.get("browser", "chrome"))
            url_to_open = yt_search["url"]
            if yt_search["site"] == "YouTube" and final_query:
                if should_play:
                    yt_direct = desktop_driver.resolve_youtube_watch_url(final_query)
                    url_to_open = yt_direct["watch_url"]
                else:
                    url_to_open = f"https://www.youtube.com/results?search_query={quote_plus(final_query)}"
            elif final_query:
                url_to_open = f"https://www.google.com/search?q={quote_plus(final_query)}"

            kw_to_verify = final_query.split()[0].lower() if final_query else "youtube"
            steps = [
                StepPlanSpec(title="Observe Windows desktop state", description="Check open browser windows.", action_type="read_ui_tree", action_payload={}, risk_tier=0),
                StepPlanSpec(
                    title=f"Search {yt_search['site']} for '{final_query}'" if final_query else f"Open {yt_search['site']} in {browser.title()}",
                    description=f"Open direct route {url_to_open} in {browser.title()}.",
                    action_type="open_url",
                    action_payload={"url": url_to_open, "expected_title_keyword": kw_to_verify, "search_query": final_query, "browser": browser},
                    risk_tier=1,
                ),
            ]
            if final_query and should_play and "results?search_query" in url_to_open:
                steps.append(StepPlanSpec(title=f"Play '{final_query}' on YouTube", description="Select top matching result via UIA/DOM.", action_type="click", action_payload={"target_kind": "youtube_first_video", "query": final_query}, risk_tier=1))
            steps.append(StepPlanSpec(title="Capture independent verification screenshot", description="Confirm playback/page state.", assigned_role="Verifier", action_type="capture_screenshot", action_payload={"scope": "full"}, risk_tier=0))

            return MissionPlanSchema(
                title=req.title or (f"YouTube: {final_query}" if final_query else f"Navigate: {url_to_open}"),
                mission_type="desktop",
                success_criteria=[f"Opened {yt_search['site']} in {browser.title()}", "Verified title & window state"],
                constraints=["Direct route first"],
                steps=steps,
            )

        # 10. Generic URL / Webpage Summary / Navigation
        target_url, target_kw = extract_target_url_and_keyword(obj)
        if "navigate" in obj_lower or "website" in obj_lower or "summarize" in obj_lower or target_url:
            url_to_open = target_url or "https://www.google.com"
            browser = "edge" if "in edge" in obj_lower else "chrome"
            if "summarize" in obj_lower or "read" in obj_lower:
                return MissionPlanSchema(
                    title=f"Read & Summarize: {url_to_open}",
                    mission_type="browser",
                    success_criteria=["DOM safely extracted and sanitized against prompt injection"],
                    constraints=["Treat DOM text as untrusted data"],
                    steps=[StepPlanSpec(title=f"Inspect DOM of {url_to_open}", description="Read page content via real Chrome profile with prompt-injection firewall.", action_type="read_dom", action_payload={"url": url_to_open}, risk_tier=0)],
                )
            return MissionPlanSchema(
                title=req.title or f"Navigate: {url_to_open}",
                mission_type="desktop",
                success_criteria=[f"Navigated to {url_to_open}"],
                constraints=["Direct URL route"],
                steps=[
                    StepPlanSpec(title="Observe desktop windows", description="List active windows.", action_type="read_ui_tree", action_payload={}, risk_tier=0),
                    StepPlanSpec(title=f"Open {url_to_open} in {browser.title()}", description="Navigate browser.", action_type="open_url", action_payload={"url": url_to_open, "expected_title_keyword": target_kw or browser, "browser": browser}, risk_tier=1),
                    StepPlanSpec(title="Capture verification screenshot", description="Record browser proof.", assigned_role="Verifier", action_type="capture_screenshot", action_payload={"scope": "full"}, risk_tier=0),
                ],
            )

        # 11. Universal App Launch / Focus / Type
        generic_app = parse_generic_app_open_intent(obj)
        if generic_app["app_name"]:
            app_name = str(generic_app["app_name"])
            text_to_type = generic_app["type_text"]
            steps = [StepPlanSpec(title=f"Launch or Focus '{app_name}'", description="Resolve from Universal App Index and bring to foreground.", action_type="launch_app", action_payload={"app_id": app_name}, risk_tier=1)]
            if text_to_type or ("notepad" in app_name.lower() and "write" in obj_lower):
                steps.append(StepPlanSpec(title=f"Type into {app_name}", description="Enter requested text cleanly.", action_type="type_text", action_payload={"text": text_to_type or "RALLY 3.0 active."}, risk_tier=1))
            steps.append(StepPlanSpec(title=f"Capture verification screenshot of {app_name}", description="Verify active window.", assigned_role="Verifier", action_type="capture_screenshot", action_payload={"scope": "full"}, risk_tier=0))
            return MissionPlanSchema(title=req.title or f"Open App: {app_name}", mission_type="desktop", success_criteria=[f"'{app_name}' visible in foreground"], constraints=[], steps=steps)

        # 12. Build Supervisor Missions
        if req.mission_type == "build" or req.workspace_path:
            return MissionPlanSchema(
                title=req.title or "Autonomous Build & Verification Mission",
                mission_type="build",
                success_criteria=["Workspace inspected", "Tests/checks verified"],
                constraints=["One writer per workspace", "Zero-cost only"],
                steps=[
                    StepPlanSpec(title="Inspect workspace and Git baseline", description="Verify project directory.", assigned_role="BuildSupervisor", action_type="open_folder", action_payload={"workspace_path": req.workspace_path or "."}, risk_tier=0),
                    StepPlanSpec(title="Execute quality checks", description="Run tests and capture exit code.", assigned_role="BuildSupervisor", action_type="run_approved_command", action_payload={"workspace_path": req.workspace_path or ".", "command": ["pytest"]}, risk_tier=1),
                ],
            )

        # 13. Optional Ollama 7B structured planner if configured & running
        ollama_plan = await self._try_ollama_plan(req)
        if ollama_plan:
            return ollama_plan

        # 14. Conservative Desktop Observation Fallback
        return MissionPlanSchema(
            title=req.title or f"Mission: {obj[:48]}",
            mission_type=req.mission_type,
            success_criteria=["Desktop state observed cleanly"],
            constraints=["Conservative fallback policy"],
            steps=[
                StepPlanSpec(title="Observe active desktop windows", description="Inspect open windows.", action_type="read_ui_tree", action_payload={}, risk_tier=0),
                StepPlanSpec(title="Capture verification screenshot", description="Record desktop evidence.", assigned_role="Verifier", action_type="capture_screenshot", action_payload={"scope": "full"}, risk_tier=0),
            ],
        )


model_router = ZeroCostModelRouter()
