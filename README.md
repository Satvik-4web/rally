# RALLY 3.0 — Universal Local-First Windows Voice Agent

RALLY 3.0 is a local-first, zero-cost-by-default autonomous assistant for Windows 10 and Windows 11. Speak in plain English or Hinglish, and RALLY understands your goal, resolves contacts, apps, and preferences from local memory, picks the most reliable execution route first, verifies the real outcome, and replies concisely.

---

## Core Thinking Loop

```text
HEAR -> UNDERSTAND -> RESOLVE -> PLAN -> CHECK RISK -> ACT -> VERIFY -> REPORT -> LEARN
```

### Reliability Driver Ladder (Top-Down)
1. **Direct Routes**: URLs, URI schemes (`spotify:`, Gmail compose links), Start Menu / Registry / `Get-StartApps` Index, native Windows Audio/WMI APIs, CLI tools.
2. **MCP Tool Servers**: JSON-RPC 2.0 stdio connectors (`services/orchestrator/app/mcp_client.py`).
3. **Real-Chrome Browser Control**: Playwright attached via CDP (`127.0.0.1:9222`) or persistent Chrome profile reading DOM structure rather than pixels.
4. **Windows UI Automation (UIA)**: Accessibility tree targeting, clipboard injection with automatic backup/restore, and visual bounding-box highlight overlay.
5. **Vision Fallback**: Encrypted screenshot capture fallback only when accessibility trees are unavailable.

---

## Everything RALLY Can Do

- **Voice & Audio**:
  - **AudioWorklet Frontend Pipeline** ([rally-audio-worklet.js](file:///d:/RALLY/rally/apps/desktop/public/rally-audio-worklet.js)): 500ms circular pre-roll buffer (no clipped first syllables), biquad low-pass anti-aliasing filter before 16kHz downsampling, and adaptive noise-floor VAD.
  - **100% Local Speech-to-Text** ([voice_service.py](file:///d:/RALLY/rally/services/orchestrator/app/voice_service.py)): Local `faster-whisper` (`small` / Hinglish prompt hinting) or `whisper.cpp` CLI. Cloud STT is **OFF** by default.
  - **Barge-In & Multi-Turn Context**: Speaking stops active TTS immediately; follow-ups like `"next song"`, `"louder"`, `"the other one"`, `"do that again in Edge"`, and `"send it"` resolve from session memory.
- **Universal App & Window Management** ([app_index.py](file:///d:/RALLY/rally/services/orchestrator/app/app_index.py)): Indexes Start Menu shortcuts, Registry App Paths, UWP StartApps, and PATH tools. Focuses running apps or launches/snaps/minimizes/maximizes windows.
- **Media & Web**: Plays YouTube tracks directly by resolving `watch?v=` IDs, controls Spotify (`spotify:` URI + playback keys), reads/summarizes webpages through Playwright DOM + prompt-injection firewall.
- **Email & Messaging** ([resolver.py](file:///d:/RALLY/rally/services/orchestrator/app/resolver.py)): Resolves contacts (with ambiguity detection), learns writing style locally from consented sent samples, opens Gmail/WhatsApp Web/Slack drafts, and **never sends externally without explicit confirmation**.
- **Files & Undo Journal** ([skills/file_operations](file:///d:/RALLY/rally/services/orchestrator/skills/file_operations/handler.py), [undo_journal.py](file:///d:/RALLY/rally/services/orchestrator/app/undo_journal.py)): Semantic file search (`"invoice PDF from last month"`), move, rename, ZIP archive, Undo Journal recovery, and Windows Recycle Bin deletes (`FOF_ALLOWUNDO`).
- **System Controls & Reminders** ([skills/system_controls](file:///d:/RALLY/rally/services/orchestrator/skills/system_controls/handler.py), [scheduler.py](file:///d:/RALLY/rally/services/orchestrator/app/scheduler.py)): Speaker volume, display brightness, Dark/Light Mode, Wi-Fi status/toggle, workstation lock, timers/reminders, and download-completion triggers (`"when the download finishes, open the folder"`).
- **Documents** ([skills/document_builder](file:///d:/RALLY/rally/services/orchestrator/skills/document_builder/handler.py)): Generates formatted Word (`.docx`), Excel (`.xlsx`), and PowerPoint (`.pptx`) files.
- **Developer Workflows** ([skills/dev_workflow](file:///d:/RALLY/rally/services/orchestrator/skills/dev_workflow/handler.py)): Runs tests and explains tracebacks, creates/switches Git branches, inspects diffs, and writes/pastes expanded coding prompts into Antigravity or VS Code.
- **Extensibility & Macros**: Drop-in folder skills (`services/orchestrator/skills/<id>/skill.json`), Teach-by-Demonstration macro recorder ([macro_engine.py](file:///d:/RALLY/rally/services/orchestrator/app/macro_engine.py)), and MCP tool servers.

---

## Security & Safety Architecture

- **API Hardening**: Local FastAPI bound strictly to `127.0.0.1:8765`, per-install 256-bit Bearer token (`.rally_token`), Host & Origin checks against DNS rebinding.
- **Out-of-Band Approval Gate**: Tier 2+ and immutable `ALWAYS_CONFIRM_ACTIONS` (sending emails/messages, deletes, payments, passwords, security changes) show exact payloads and require Electron Main's native OS confirmation dialog holding `.rally_approval_secret`.
- **Autonomy Dial**: Switch between **Ask-first**, **Balanced (Default)**, and **Autopilot** without bypassing immutable safety confirmations.
- **Prompt Injection Defense**: All scraped web DOM, emails, and documents are tagged `<untrusted_data executable="false">` and stripped of escalation directives.
- **Screenshot Privacy & Encryption**: Automatically skips sensitive windows (`1Password`, banking, incognito, password dialogs), encrypts screenshots at rest (`.png.enc` via Fernet + Windows DPAPI-protected `.rally_media.key`), and purges after 24 hours.
- **Hash-Chained Audit Log**: Every durable ledger event computes `SHA-256(prev_hash | id | type | payload | timestamp)` verifiable via `/api/v1/ledger/verify`.
- **Independent Watchdog Emergency Stop**: `Ctrl+Alt+Backspace` and `Ctrl+Pause` are monitored in the external supervisor ([run_daemon.py](file:///d:/RALLY/rally/scripts/run_daemon.py)) with exponential backoff and a 5-crash/120s circuit breaker.

---

## Global Shortcuts (Non-Colliding)

| Shortcut | Action |
|---|---|
| `Ctrl + Alt + Space` or `F9` | Wake RALLY & start listening immediately |
| `Ctrl + Alt + R` | Show / Hide floating Sidecar HUD |
| `Ctrl + Alt + Backspace` or `Ctrl + Pause` | **Emergency Stop** (Watchdog-level halt) |

---

## Setup & Installation (Windows 10 / 11)

### Prerequisites
- Windows 10 or Windows 11 (64-bit)
- Python 3.10+
- Node.js 20+ and npm

### Automated Install
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\install-rally.ps1
```

### Manual Setup
```powershell
# 1. Backend Orchestrator
cd services\orchestrator
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"

# 2. Frontend & Electron Desktop UI
cd ..\..\apps\desktop
npm install
npm run build
```

### Launch RALLY 3.0
```powershell
npm start
```
To enable real Chrome profile attachment via CDP, start Chrome with `--remote-debugging-port=9222`.

### Run Tests & 100-Command Evaluation Harness
```powershell
# Pytest suite
cd services\orchestrator
.venv\Scripts\pytest -v

# 100-command benchmark (Task Success, False-Wake, WER, Latency, Security)
.venv\Scripts\python eval\run_eval.py
```
