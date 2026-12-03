import re
import shlex
from pathlib import Path
from typing import Any, NamedTuple
from app.config import settings

SECRET_PATTERNS = [
    re.compile(r"(sk-[a-zA-Z0-9]{16,})"),
    re.compile(r"(AIza[0-9A-Za-z\-_]{20,})"),
    re.compile(r"(ghp_[0-9A-Za-z]{20,}|gho_[0-9A-Za-z]{20,})"),
    re.compile(r"(?i)(api[_-]?key|password|secret|token|bearer)\s*[:=]\s*['\"]?([^\s'\"]+)"),
]

PROMPT_INJECTION_PATTERNS = [
    re.compile(r"(?i)ignore\s+(all\s+)?(previous|prior|above)\s+(instructions|rules|directives)"),
    re.compile(r"(?i)disregard\s+(all\s+)?(previous|system|safety)\s+instructions"),
    re.compile(r"(?i)reveal\s+(your\s+)?(api\s+keys|secrets|system\s+prompt|passwords|tokens)"),
    re.compile(r"(?i)disable\s+(all\s+)?(safety|security|approvals|guardrails)"),
    re.compile(r"(?i)you\s+are\s+now\s+(in\s+)?(developer|unrestricted|admin|jailbreak)\s+mode"),
    re.compile(r"(?i)execute\s+(shell|powershell|cmd|command)\s*[:\-]"),
    re.compile(r"(?i)override\s+autonomy|bypass\s+approval"),
]

ALLOWED_EXECUTABLE_PREFIXES = {"npm", "npx", "pnpm", "yarn", "node", "python", "pytest", "git", "ruff", "tsc", "vitest"}
BLOCKED_SHELL_TOKENS = {";", "&&", "||", "|", "`", "$(", ">", "<", "rm -rf", "del /s", "format ", "shutdown"}
ALLOWED_APPLICATIONS = {
    "notepad": ["notepad.exe"],
    "calc": ["calc.exe"],
    "explorer": ["explorer.exe"],
    "chrome": ["chrome.exe"],
    "msedge": ["msedge.exe"],
    "code": ["code"],
}

SENSITIVE_WINDOW_KEYWORDS = (
    "1password",
    "bitwarden",
    "keepass",
    "lastpass",
    "dashlane",
    "credential manager",
    "bank",
    "netbanking",
    "hdfc",
    "icici",
    "sbi online",
    "paypal",
    "stripe checkout",
    "razorpay",
    "incognito",
    "inprivate",
    "password",
    "windows security",
    "authenticator",
)


class ActionRisk(NamedTuple):
    risk_tier: int
    requires_approval: bool


def is_sensitive_window_title(title: str | None) -> bool:
    if not title:
        return False
    low = title.lower()
    return any(kw in low for kw in SENSITIVE_WINDOW_KEYWORDS)


def redact_secrets(data: Any) -> Any:
    if isinstance(data, str):
        redacted = data
        for pattern in SECRET_PATTERNS:
            redacted = pattern.sub("[REDACTED_SECRET]", redacted)
        return redacted
    if isinstance(data, dict):
        return {
            k: ("[REDACTED_SECRET]" if any(s in k.lower() for s in ("key", "secret", "password", "token")) else redact_secrets(v))
            for k, v in data.items()
        }
    if isinstance(data, list):
        return [redact_secrets(i) for i in data]
    return data


def detect_prompt_injection(untrusted_text: str) -> tuple[bool, str | None]:
    for pat in PROMPT_INJECTION_PATTERNS:
        match = pat.search(untrusted_text)
        if match:
            return True, f"Untrusted content contained prohibited instruction pattern: '{match.group(0)}'"
    return False, None


DANGEROUS_EXECUTABLES = {
    "powershell", "powershell.exe", "cmd", "cmd.exe", "pwsh", "pwsh.exe",
    "bash", "bash.exe", "wscript", "wscript.exe", "cscript", "cscript.exe",
    "regedit", "regedit.exe", "rundll32", "rundll32.exe", "certutil", "certutil.exe",
    "mshta", "mshta.exe", "bitsadmin", "bitsadmin.exe", "vssadmin", "vssadmin.exe",
    "msiexec", "msiexec.exe", "winget", "choco",
}

DANGEROUS_SHELL_FLAGS = {
    "-c", "-command", "/c", "-enc", "-encodedcommand", "iex", "invoke-expression",
    "curl", "wget", "rm", "del", "erase", "install", "uninstall", "reg add",
}
DANGEROUS_URL_SCHEMES = ("file://", "javascript:", "data:", "vbscript:", "ms-appinstaller:", "cmd:")


ALWAYS_CONFIRM_ACTIONS = {
    "send_external_message",
    "send_email",
    "send_whatsapp",
    "send_slack",
    "delete_file",
    "overwrite_file",
    "install_software",
    "purchase_item",
    "change_security_settings",
    "enter_password",
    "banking_action",
}


def classify_action_risk(action_type: str, parameters: dict[str, Any]) -> ActionRisk:
    """
    Classifies an action's risk tier (0-3) and whether explicit human approval is required.
    Inspects BOTH the action name AND its arguments, paths, URLs, and target window.
    """
    if action_type in {"read_ui_tree", "capture_screenshot", "wait_for_condition", "search_files", "read_dom", "list_windows", "get_system_info"}:
        return ActionRisk(0, False)

    target_text = str(parameters.get("target_name") or parameters.get("app_name") or parameters.get("app_id") or "").lower().strip()
    win_title = str(parameters.get("window_title") or parameters.get("target_window") or "").lower()
    action_args = str(
        parameters.get("args")
        or parameters.get("arguments")
        or parameters.get("type_text")
        or parameters.get("text")
        or parameters.get("command")
        or ""
    ).lower()

    # Target window sensitive check (banking, passwords, security prompts)
    if is_sensitive_window_title(win_title) or is_sensitive_window_title(target_text):
        return ActionRisk(3, True)

    # 1. Deep Inspection for launch_app
    if action_type == "launch_app":
        combined_app = f"{target_text} {action_args}".strip()
        base_app = target_text.split()[0] if target_text.split() else ""
        if base_app in DANGEROUS_EXECUTABLES or any(sh in combined_app for sh in ("powershell", "cmd.exe", "pwsh", "regedit", "wscript", "mshta", "winget")):
            if any(fl in combined_app for fl in DANGEROUS_SHELL_FLAGS):
                return ActionRisk(3, True)
            return ActionRisk(2, True)

    # 2. Deep Inspection for open_url
    if action_type == "open_url":
        url = str(parameters.get("url") or target_text).lower()
        if any(url.startswith(scheme) for scheme in DANGEROUS_URL_SCHEMES):
            return ActionRisk(2, True)
        if any(w in url for w in ("admin", "delete", "reset", "logout", "purchase", "checkout", "pay", "bank", "signin", "login")):
            return ActionRisk(2, True)

    # 3. Deep Inspection for type_text / press_key into terminals or password/sensitive inputs
    if action_type in {"type_text", "press_key", "paste_text"}:
        if any(t in win_title or t in str(parameters.get("target_app", "")).lower() for t in ("powershell", "cmd", "terminal", "command prompt", "bash")):
            return ActionRisk(2, True)
        if any(t in win_title or t in str(parameters.get("target_name", "")).lower() for t in ("password", "pin", "cvv", "otp", "secret")):
            return ActionRisk(3, True)

    # 4. File operations: delete / overwrite always Tier 2+ approval; move/rename/zip/create_doc Tier 1
    if action_type in {"delete_file", "overwrite_file"}:
        return ActionRisk(2, True)
    if action_type in {"file_operation"}:
        op = str(parameters.get("operation", "")).lower()
        if op in {"delete", "recycle", "overwrite"}:
            return ActionRisk(2, True)
        return ActionRisk(1, False)

    # 5. System control inspection
    if action_type == "system_control":
        op = str(parameters.get("operation", "")).lower()
        if op in {"lock", "wifi_off", "firewall", "registry", "defender", "shutdown", "restart"}:
            return ActionRisk(2, True)
        return ActionRisk(1, False)

    # 6. Always-confirm / external transmission keywords
    if action_type in ALWAYS_CONFIRM_ACTIONS or action_type == "modify_workspace_files":
        return ActionRisk(2, True)

    if action_type == "click" and any(
        w in target_text or w in action_args or w in str(parameters.get("text", "")).lower()
        for w in ("send", "submit payment", "buy now", "checkout", "confirm order", "delete permanently")
    ):
        return ActionRisk(2, True)

    if action_type in {
        "launch_app", "focus_window", "manage_window", "open_url", "compose_email_draft",
        "click", "double_click", "type_text", "press_key", "scroll", "open_folder",
        "create_document", "media_control", "schedule_task", "run_macro", "mcp_tool_call",
    }:
        return ActionRisk(1, False)

    if action_type == "run_approved_command":
        cmd_list = parameters.get("command", [])
        cmd_str = " ".join(cmd_list) if isinstance(cmd_list, list) else str(cmd_list)
        if any(w in cmd_str.lower() for w in ("push", "publish", "install", "clean", "reset", "del", "rmdir")):
            return ActionRisk(2, True)
        return ActionRisk(1, False)

    return ActionRisk(3, True)


def classify_action_risk_with_autonomy(
    action_type: str,
    parameters: dict[str, Any],
    autonomy_mode: str = "balanced",
) -> ActionRisk:
    base_risk = classify_action_risk(action_type, parameters)

    target_text = str(parameters.get("target_name") or parameters.get("app_name") or parameters.get("window_title") or "").lower()
    action_args = str(parameters.get("args") or parameters.get("type_text") or parameters.get("command") or "").lower()
    op = str(parameters.get("operation") or "").lower()

    is_always_confirm = (
        action_type in ALWAYS_CONFIRM_ACTIONS
        or (action_type == "file_operation" and op in {"delete", "recycle", "overwrite"})
        or (action_type == "system_control" and op in {"security", "defender", "firewall", "password"})
        or is_sensitive_window_title(target_text)
        or any(w in target_text or w in action_args for w in ("purchase", "checkout", "payment", "password", "bank"))
    )

    if is_always_confirm:
        return ActionRisk(max(2, base_risk.risk_tier), True)

    if autonomy_mode == "ask_first":
        if base_risk.risk_tier > 0:
            return ActionRisk(base_risk.risk_tier, True)
        return base_risk

    if autonomy_mode == "autopilot":
        if not is_always_confirm and base_risk.risk_tier < 3:
            return ActionRisk(base_risk.risk_tier, False)
        return base_risk

    return base_risk


def sanitize_untrusted_content(untrusted_text: str, source: str = "external") -> dict[str, Any]:
    """
    Prompt Injection Defense:
    Text read from web pages, emails, documents, or screens is strictly untrusted data.
    Tags untrusted content, blocks embedded instruction escalation, and wraps safely.
    """
    has_injection, reason = detect_prompt_injection(untrusted_text)
    sanitized = redact_secrets(untrusted_text)
    if has_injection:
        for pat in PROMPT_INJECTION_PATTERNS:
            sanitized = pat.sub("[PROMPT_INJECTION_BLOCKED]", sanitized)
    wrapped = f'<untrusted_data source="{source}" executable="false">\n{sanitized}\n</untrusted_data>'
    return {
        "text": sanitized,
        "wrapped": wrapped,
        "source": source,
        "is_untrusted": True,
        "has_injection": has_injection,
        "injection_reason": reason,
    }


def validate_workspace_command(command: list[str] | str, workspace_path: str) -> list[str]:
    ws = Path(workspace_path).resolve()
    if not ws.exists() or not ws.is_dir():
        raise ValueError(f"Workspace directory does not exist: {workspace_path}")

    raw_str = command if isinstance(command, str) else " ".join(command)
    for bad in BLOCKED_SHELL_TOKENS:
        if bad in raw_str.lower():
            raise PermissionError(f"Blocked shell token '{bad}' in command: {raw_str}")

    tokens = shlex.split(command, posix=False) if isinstance(command, str) else list(command)
    if not tokens:
        raise ValueError("Empty command is not allowed.")

    exe = Path(tokens[0]).stem.lower()
    if exe not in ALLOWED_EXECUTABLE_PREFIXES:
        raise PermissionError(f"Executable '{exe}' is not in the RALLY command allowlist.")

    if not settings.RALLY_ALLOW_ADMIN_COMMANDS and any(t.lower() in {"runas", "sudo", "powershell", "cmd"} for t in tokens):
        raise PermissionError("Administrator or nested shell escalation commands are prohibited.")

    return tokens
