import os
import subprocess
import sys
import time
import urllib.parse
from typing import Any, Optional

from app.browser_driver import browser_driver
from app.desktop_driver import desktop_driver

GMAIL_COMPOSE_BASE = "https://mail.google.com/mail/?view=cm&fs=1"


class DriverLadder:
    """
    RALLY 3.0 Driver Ladder:
    Rung 1: Direct routes (URLs, URIs, CLI, Start Menu, Native OS APIs)
    Rung 2: MCP tool servers (local filesystem/git/user tools)
    Rung 3: Real-Chrome Playwright DOM control
    Rung 4: Windows UI Automation + Clipboard Injection + Target Highlight
    Rung 5: Vision fallback (Screenshot + coordinates, last resort)
    """

    # --- Rung 1: Direct Routes ---

    def execute_direct_route(self, route_type: str, params: dict[str, Any]) -> dict[str, Any]:
        browser = str(params.get("browser", "chrome"))

        if route_type == "open_url":
            url = params.get("url")
            if not url:
                raise ValueError("Direct route open_url requires 'url' parameter.")
            res = desktop_driver.open_url_in_desktop_browser(
                url,
                expected_title_keyword=params.get("expected_title_keyword"),
                browser=browser,
            )
            return {"rung": 1, "method": "direct_url", "url": url, "browser": browser, "result": res}

        if route_type == "launch_app":
            app_name = params.get("app_name") or params.get("target_name") or params.get("app_id")
            res = desktop_driver.launch_app(str(app_name), args=params.get("args"))
            return {"rung": 1, "method": "direct_app_launch", "app": app_name, "result": res}

        if route_type == "play_youtube":
            query = str(params.get("query", ""))
            video_id = params.get("video_id")
            if video_id:
                url = f"https://www.youtube.com/watch?v={video_id}&autoplay=1"
            else:
                yt_res = desktop_driver.resolve_youtube_watch_url(query)
                url = yt_res["watch_url"]
            res = desktop_driver.open_url_in_desktop_browser(url, expected_title_keyword="youtube", browser=browser)
            return {"rung": 1, "method": "youtube_direct_watch_route", "url": url, "result": res}

        if route_type == "play_spotify":
            query = params.get("query")
            res = desktop_driver.control_spotify(query=query, should_play=bool(params.get("should_play", True)))
            return {"rung": 1, "method": "spotify_uri_protocol", "result": res}

        if route_type == "compose_email_draft":
            channel = str(params.get("channel", "gmail")).lower()
            recipient = str(params.get("recipient", ""))
            subject = str(params.get("subject", ""))
            body = str(params.get("body", ""))

            if channel == "whatsapp":
                phone = "".join(ch for ch in str(params.get("phone") or recipient) if ch.isdigit())
                wa_url = f"https://web.whatsapp.com/send?phone={phone}&text={urllib.parse.quote(body)}"
                res = desktop_driver.open_url_in_desktop_browser(wa_url, expected_title_keyword="whatsapp", browser=browser)
                return {"rung": 1, "method": "whatsapp_web_compose_url", "recipient": recipient, "body": body, "url": wa_url, "result": res}

            if channel == "slack":
                slack_url = "https://app.slack.com/client"
                res = desktop_driver.open_url_in_desktop_browser(slack_url, expected_title_keyword="slack", browser=browser)
                return {"rung": 1, "method": "slack_web_route", "recipient": recipient, "body": body, "url": slack_url, "result": res}

            query_params = {"to": recipient, "su": subject, "body": body}
            gmail_url = f"{GMAIL_COMPOSE_BASE}&{urllib.parse.urlencode(query_params)}"
            res = desktop_driver.open_url_in_desktop_browser(gmail_url, expected_title_keyword="mail", browser=browser)
            return {
                "rung": 1,
                "method": "gmail_compose_url",
                "recipient": recipient,
                "subject": subject,
                "body": body,
                "url": gmail_url,
                "result": res,
            }

        if route_type == "run_cli":
            command = params.get("command")
            cwd = params.get("cwd", ".")
            proc = subprocess.run(
                command,
                cwd=cwd,
                capture_output=True,
                text=True,
                shell=False,
                timeout=params.get("timeout", 30),
            )
            return {
                "rung": 1,
                "method": "cli_command",
                "exit_code": proc.returncode,
                "stdout": proc.stdout[:2000],
                "stderr": proc.stderr[:2000],
            }

        raise NotImplementedError(f"Direct route type '{route_type}' is not supported.")

    # --- Rung 2: MCP Tool Servers ---

    async def execute_mcp_tool(self, server_name: str, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        from app.mcp_client import mcp_manager
        res = await mcp_manager.call_tool(server_name, tool_name, arguments)
        return {"rung": 2, "method": "mcp_tool_call", "server": server_name, "tool": tool_name, "result": res}

    # --- Rung 3: Real-Chrome Browser DOM Control ---

    async def execute_browser_dom(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        if action == "navigate":
            res = await browser_driver.navigate(params["url"])
            return {"rung": 3, "method": "playwright_dom_navigate", "result": res}
        if action == "read_dom":
            res = await browser_driver.read_dom_summary(params.get("url", "current"))
            return {"rung": 3, "method": "playwright_dom_read", "result": res}
        if action == "click_element":
            res = await browser_driver.click(params.get("selector"), text=params.get("text"), url=params.get("url"))
            return {"rung": 3, "method": "playwright_dom_click", "result": res}
        if action == "fill_input":
            res = await browser_driver.type_text(params["selector"], params.get("value", ""), url=params.get("url"))
            return {"rung": 3, "method": "playwright_dom_fill", "result": res}
        raise NotImplementedError(f"Browser DOM action '{action}' is not supported.")

    # --- Rung 4: Windows UI Automation (UIA) & Clipboard Injection ---

    def execute_uia_action(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        if action == "paste_text_to_focused":
            text = params.get("text", "")
            backup_clipboard = self._get_clipboard_text()
            try:
                self._set_clipboard_text(text)
                desktop_driver.press_key("ctrl+v")
                time.sleep(0.15)
                if params.get("submit_enter"):
                    desktop_driver.press_key("enter")
                return {"rung": 4, "method": "clipboard_paste", "length": len(text), "submitted": bool(params.get("submit_enter"))}
            finally:
                if backup_clipboard is not None:
                    time.sleep(0.2)
                    self._set_clipboard_text(backup_clipboard)

        if action == "focus_element":
            res = desktop_driver.focus_window(params.get("window_id", ""))
            return {"rung": 4, "method": "uia_focus", "result": res}

        raise NotImplementedError(f"UIA action '{action}' is not supported.")

    # --- Rung 5: Vision Fallback ---

    def execute_vision_fallback(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        shot = desktop_driver.capture_screenshot()
        return {"rung": 5, "method": "vision_fallback", "screenshot_path": shot.get("local_path")}

    def _get_clipboard_text(self) -> Optional[str]:
        if sys.platform != "win32":
            return None
        try:
            import win32clipboard
            win32clipboard.OpenClipboard()
            try:
                if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_UNICODETEXT):
                    return win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT)
            finally:
                win32clipboard.CloseClipboard()
        except Exception:
            pass
        return None

    def _set_clipboard_text(self, text: str) -> None:
        if sys.platform != "win32":
            return
        try:
            import win32clipboard
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardData(win32clipboard.CF_UNICODETEXT, text)
            finally:
                win32clipboard.CloseClipboard()
        except Exception:
            pass


driver_ladder = DriverLadder()
