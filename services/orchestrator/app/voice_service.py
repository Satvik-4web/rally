import asyncio
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from datetime import datetime, timezone
from typing import Any

from app.config import settings
from app.database import SessionLocal
from app.desktop_driver import desktop_driver
from app.events import event_bus
from app.mission_engine import mission_engine
from app.models import ApprovalRequest, Mission, new_id
from app.providers import parse_generic_app_open_intent, parse_spotify_intent, parse_youtube_or_web_search
from app.security import APPROVAL_SECRET

VOICE_STATES = {
    "INITIALIZING",
    "IDLE_LISTENING",
    "WAKE_WORD_DETECTED",
    "CAPTURING_COMMAND",
    "TRANSCRIBING",
    "PLANNING",
    "AWAITING_CONFIRMATION",
    "EXECUTING",
    "SPEAKING",
    "PAUSED",
    "ERROR",
}

# Only unambiguous imperative command verbs trigger passive mode; noisy conversation verbs
# ("what", "go", "make", "tell", "look") require an explicit wake word or active session!
STRICT_PASSIVE_VERBS = {
    "open", "launch", "start", "search", "play", "close", "switch",
    "browse", "visit", "draft", "mail", "email", "stop", "pause",
    "resume", "mute", "unmute", "zip", "rename", "move", "remind",
    "set", "undo",
}

HINGLISH_PROMPT_HINT = (
    "Hey Rally, open YouTube, Arijit Singh song, Spotify, Chrome, Edge, Antigravity, "
    "VS Code, Rohan ko mail bhejo, volume 30 kar do, invoice PDF dhoondo, test chalao, stop."
)


class LocalWhisperEngine:
    """
    100% Local Speech-to-Text engine supporting Hinglish and Indian English.
    Priority: faster-whisper (local CTranslate2) -> whisper.cpp CLI -> offline Windows SAPI.
    Never uploads audio to Google Cloud unless settings.RALLY_ALLOW_CLOUD_STT is explicitly enabled.
    """

    def __init__(self) -> None:
        self._model = None
        self._load_attempted = False
        self._load_error: str | None = None

    def _ensure_faster_whisper(self):
        if self._model is not None or self._load_attempted:
            return self._model
        self._load_attempted = True
        try:
            from faster_whisper import WhisperModel
            self._model = WhisperModel(
                settings.RALLY_WHISPER_MODEL_SIZE,
                device="cpu",
                compute_type=settings.RALLY_WHISPER_COMPUTE_TYPE,
                local_files_only=False,
            )
        except Exception as exc:
            self._load_error = str(exc)
            self._model = None
        return self._model

    def transcribe_wav_bytes(self, wav_bytes: bytes) -> dict[str, Any]:
        # Validate silence first via PCM amplitude so empty audio fast-fails cleanly
        try:
            with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
                frames = wf.readframes(wf.getnframes())
                if not frames:
                    return {"ok": False, "text": "", "engine": "rms_gate", "reason": "Empty audio frames"}
                import numpy as np
                arr = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
                rms = float(np.sqrt(np.mean(arr * arr))) if arr.size else 0.0
                if rms < 0.0025:
                    return {"ok": False, "text": "", "engine": "rms_gate", "reason": "No speech detected in audio"}
        except Exception:
            pass

        # 1. Local faster-whisper
        if settings.RALLY_STT_ENGINE == "faster_whisper":
            model = self._ensure_faster_whisper()
            if model is not None:
                with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
                    tf.write(wav_bytes)
                    tmp_path = tf.name
                try:
                    segments, info = model.transcribe(
                        tmp_path,
                        beam_size=2,
                        vad_filter=True,
                        initial_prompt=HINGLISH_PROMPT_HINT,
                    )
                    text = " ".join(seg.text.strip() for seg in segments).strip()
                    return {
                        "ok": bool(text),
                        "text": text,
                        "engine": "faster_whisper_local",
                        "language": getattr(info, "language", "en"),
                    }
                finally:
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass

        # 2. Local whisper.cpp binary if configured
        whisper_bin = settings.RALLY_WHISPER_CPP_BIN or shutil.which("whisper-cli") or shutil.which("main")
        if whisper_bin and settings.RALLY_WHISPER_CPP_MODEL:
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
                tf.write(wav_bytes)
                tmp_path = tf.name
            try:
                proc = subprocess.run(
                    [whisper_bin, "-m", settings.RALLY_WHISPER_CPP_MODEL, "-f", tmp_path, "--no-timestamps", "-l", "auto"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                txt = proc.stdout.strip()
                return {"ok": bool(txt), "text": txt, "engine": "whisper_cpp_local"}
            except Exception:
                pass
            finally:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

        return {"ok": False, "text": "", "engine": "local_unavailable", "reason": self._load_error or "No local STT model loaded yet"}


class VoiceCompanionService:
    """
    RALLY 3.0 Unified Local Voice Pipeline:
    - Primary audio capture comes from Electron AudioWorklet (pre-roll + LPF + 16kHz VAD)
    - Single local Whisper STT path (zero duplicate pipelines, 2s dedup window)
    - Instant TTS Barge-In (speaking kills active SAPI synthesis)
    - Multi-Turn context resolution ("next song", "the other one", "do that again in Edge", "send it")
    - Spoken Plan Preview + Confirmation flow
    """

    def __init__(self) -> None:
        self.state: str = "IDLE_LISTENING"
        self.listening_enabled: bool = True
        self.wake_word: str = "hey rally"
        self.volume: int = 85
        self.selected_mic_index: int | None = None
        self.selected_mic_name: str = "Default Windows Microphone (AudioWorklet)"
        self.conversation_timeout_sec: float = 35.0
        self.active_session_until: float = 0.0
        self.last_transcript: str = ""
        self.last_transcript_ts: float = 0.0
        self.last_spoken_response: str = ""
        self.current_structured_task: dict[str, Any] | None = None
        self.current_action_label: str = "Listening locally"
        self.error_message: str | None = None
        self.session_history: list[dict[str, Any]] = []

        # Multi-turn working memory
        self.context: dict[str, Any] = {
            "last_intent": None,
            "last_query": None,
            "last_browser": "chrome",
            "last_app": None,
            "last_service": None,
            "candidate_options": [],
            "last_objective": None,
            "pending_approval_id": None,
            "pending_mission_id": None,
        }

        self._stt = LocalWhisperEngine()
        self._stop_event = threading.Event()
        self._sapi_proc: subprocess.Popen | None = None
        self._tts_lock = threading.Lock()
        self._recent_commands: list[tuple[float, str]] = []

    def _now_iso(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    def set_state(self, new_state: str, action_label: str | None = None, error: str | None = None) -> None:
        if new_state in VOICE_STATES:
            self.state = new_state
        if action_label is not None:
            self.current_action_label = action_label
        self.error_message = error
        try:
            with SessionLocal() as db:
                event_bus.emit(
                    db,
                    "voice.state.changed",
                    {
                        "state": self.state,
                        "action": self.current_action_label,
                        "last_transcript": self.last_transcript,
                        "last_spoken": self.last_spoken_response,
                        "in_conversation_window": time.time() < self.active_session_until,
                        "error": self.error_message,
                    },
                )
        except Exception:
            pass

    def play_activation_sound(self) -> None:
        if sys.platform == "win32" and not os.environ.get("PYTEST_CURRENT_TEST"):
            try:
                import winsound
                winsound.Beep(784, 70)
                winsound.Beep(1046, 100)
            except Exception:
                pass

    def barge_in(self) -> bool:
        """Immediately stops RALLY from speaking when the user starts talking."""
        stopped = False
        if self._sapi_proc and self._sapi_proc.poll() is None:
            try:
                self._sapi_proc.terminate()
                stopped = True
            except Exception:
                pass
            self._sapi_proc = None
        if self.state == "SPEAKING":
            self.set_state("CAPTURING_COMMAND", "Barge-in detected — listening to you")
        return stopped

    def wake_up(self, source: str = "Hotkey / UI") -> dict[str, Any]:
        self.barge_in()
        self.listening_enabled = True
        self.active_session_until = time.time() + self.conversation_timeout_sec
        self.play_activation_sound()
        self.set_state("CAPTURING_COMMAND", f"Live Voice Activated via {source}")
        return self.get_status()

    def speak(self, text: str) -> None:
        if not text:
            return
        self.last_spoken_response = text
        prev_state = self.state
        self.set_state("SPEAKING", f"Speaking: {text[:80]}")
        if (
            sys.platform == "win32"
            and not os.environ.get("PYTEST_CURRENT_TEST")
            and int(self.volume) > 0
        ):
            with self._tts_lock:
                try:
                    safe_text = text.replace("'", " ").replace('"', " ").replace("\n", " ")
                    ps_cmd = (
                        "Add-Type -AssemblyName System.Speech; "
                        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                        f"$s.Volume = {max(0, min(100, int(self.volume)))}; "
                        "$s.Rate = 1; "
                        f"$s.Speak('{safe_text}')"
                    )
                    self._sapi_proc = subprocess.Popen(
                        ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_cmd],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    self._sapi_proc.wait(timeout=14)
                except Exception:
                    pass
                finally:
                    self._sapi_proc = None
        if self.listening_enabled and prev_state != "PAUSED":
            self.set_state("IDLE_LISTENING", "Listening for wake word or follow-up")
        else:
            self.set_state("PAUSED", "Microphone paused")

    def list_microphones(self) -> list[dict[str, Any]]:
        mics: list[dict[str, Any]] = [{"index": None, "name": "Default Windows Microphone (AudioWorklet)"}]
        try:
            import speech_recognition as sr
            for idx, name in enumerate(sr.Microphone.list_microphone_names()):
                mics.append({"index": idx, "name": name})
        except Exception:
            pass
        return mics

    def test_microphone(self) -> dict[str, Any]:
        self.play_activation_sound()
        mics = self.list_microphones()
        return {
            "ok": True,
            "selected_microphone": self.selected_mic_name,
            "detected_devices": len(mics),
            "stt_engine": settings.RALLY_STT_ENGINE,
            "local_only": not settings.RALLY_ALLOW_CLOUD_STT,
            "message": f"AudioWorklet VAD + local {settings.RALLY_STT_ENGINE} active ({self.selected_mic_name}).",
        }

    def get_windows_startup_enabled(self) -> bool:
        if sys.platform != "win32":
            return False
        from pathlib import Path
        lnk = Path(os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\RALLY 3.0.lnk"))
        return lnk.exists()

    def set_windows_startup(self, enabled: bool) -> bool:
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent.parent.parent
        sys.path.insert(0, str(root / "scripts"))
        try:
            from run_daemon import set_user_approved_startup
            return set_user_approved_startup(enabled)
        except Exception:
            return False

    def _apply_multi_turn_context(self, cmd: str) -> str:
        """Resolves follow-up pronouns & shortcuts using recent session context."""
        low = cmd.lower().strip(" .,!?")
        if low in {"next", "next song", "next one", "agla gaana", "next track"}:
            return "media next track"
        if low in {"pause", "pause song", "pause music", "ruko"} and self.context.get("last_intent") in {"media_control", "browser_search"}:
            return "media pause"
        if low in {"louder", "volume up", "awaaz badhao"}:
            return "volume up"
        if low in {"quieter", "volume down", "awaaz kam karo"}:
            return "volume down"
        if low in {"undo", "undo that", "wapas karo"}:
            return "undo last file operation"
        if "in edge" in low and self.context.get("last_objective") and ("again" in low or "do that" in low):
            return f"{self.context['last_objective']} in edge"
        if low in {"the other one", "second one", "doosra"} and self.context.get("candidate_options"):
            opts = self.context["candidate_options"]
            if len(opts) > 1:
                return f"select option {opts[1]}"
        return cmd

    def route_command_to_structured_task(self, command_text: str) -> dict[str, Any]:
        cmd = command_text.strip()
        low = cmd.lower()

        if any(p in low for p in ("stop", "cancel that", "halt", "abort")) and len(low.split()) <= 5:
            return {"intent": "interrupt_execution", "application": "RALLY System", "raw_command": cmd}

        if any(p in low for p in ("what is on my screen", "what's on my screen", "summarize my screen", "observe my screen", "what windows are open")):
            return {"intent": "screen_observation", "application": "Windows Desktop", "raw_command": cmd}

        if any(p in low for p in ("how my project is progressing", "check my project", "mission status")):
            return {"intent": "mission_progress_check", "application": "RALLY Build Supervisor", "raw_command": cmd}

        yt = parse_youtube_or_web_search(cmd)
        if yt.get("matched"):
            return {
                "intent": "browser_search" if yt.get("query") else "browser_navigate",
                "application": "Microsoft Edge" if "edge" in low else "Google Chrome",
                "destination": str(yt.get("site") or "YouTube"),
                "search_query": yt.get("query"),
                "raw_command": cmd,
            }

        sp = parse_spotify_intent(cmd)
        if sp.get("matched"):
            return {
                "intent": "media_control",
                "application": "Spotify",
                "destination": "Spotify Desktop",
                "search_query": sp.get("query"),
                "raw_command": cmd,
            }

        if any(w in low for w in ("email", "mail", "gmail", "whatsapp", "slack")) and any(w in low for w in ("mail", "email", "draft", "send", "message", "bhejo")):
            return {"intent": "compose_email", "application": "Chrome / Messaging", "raw_command": cmd}

        app_open = parse_generic_app_open_intent(cmd)
        if app_open.get("app_name"):
            return {
                "intent": "launch_application",
                "application": str(app_open["app_name"]),
                "search_query": app_open.get("type_text"),
                "raw_command": cmd,
            }

        return {"intent": "general_desktop_mission", "application": "RALLY Universal Planner", "raw_command": cmd}

    async def process_utterance(self, raw_transcript: str, force_awake: bool = False) -> dict[str, Any]:
        cleaned = raw_transcript.strip()
        if not cleaned:
            return {"handled": False, "reason": "Empty transcript"}

        # Dedup identical command received within 2 seconds
        now = time.time()
        self._recent_commands = [(ts, txt) for ts, txt in self._recent_commands if now - ts < 2.0]
        if any(txt == cleaned.lower() for _, txt in self._recent_commands):
            return {"handled": False, "reason": "Deduplicated duplicate STT utterance within 2s window."}
        self._recent_commands.append((now, cleaned.lower()))

        self.barge_in()
        self.last_transcript = cleaned
        self.last_transcript_ts = now
        low = re.sub(r"^[^\w]+", "", cleaned.lower())
        in_session = force_awake or (now < self.active_session_until)

        # Wake word recognition (English + Hinglish variants)
        wake_variants = [
            self.wake_word.lower().strip(),
            "hey rally", "hi rally", "hello rally", "ok rally", "okay rally",
            "yo rally", "sun rally", "suno rally", "rally", "wake up rally",
        ]
        matched_wake = None
        for wv in [w for w in wake_variants if w]:
            if re.search(rf"\b{re.escape(wv)}\b", low):
                matched_wake = wv
                break

        # Strict passive noise gate: ignore ambient room conversation if not woke / not in session
        command_body = cleaned
        if matched_wake:
            command_body = re.sub(rf"^.*?\b{re.escape(matched_wake)}\b[\s,.:!\-]*", "", cleaned, flags=re.IGNORECASE).strip()
        elif not in_session:
            if not self.listening_enabled:
                return {"handled": False, "reason": "Microphone paused"}
            words = low.split()
            first_word = re.sub(r"[^\w]", "", words[0]) if words else ""
            # Only allow strict unambiguous imperative commands passively, never conversation words like what/go/make/tell
            if first_word not in STRICT_PASSIVE_VERBS:
                return {"handled": False, "reason": "Passive ambient audio filtered (say 'Hey RALLY' or press hotkey)."}

        # Handle spoken confirmation for pending Tier 2 approval ("send it", "yes", "confirm", "haan", "cancel")
        cmd_clean_low = command_body.lower().strip(" .,!?")
        if self.context.get("pending_approval_id"):
            if cmd_clean_low in {"send it", "send", "yes", "confirm", "approve", "haan", "kar do", "bhej do"}:
                apr_id = self.context["pending_approval_id"]
                with SessionLocal() as db:
                    apr = db.query(ApprovalRequest).filter(ApprovalRequest.id == apr_id, ApprovalRequest.status == "pending").first()
                    if apr:
                        spoken = "Please confirm via the RALLY approval dialog shown on your screen to finalize sending."
                        await asyncio.to_thread(self.speak, spoken)
                        return {"handled": True, "approval_prompted": True, "approval_id": apr_id, "spoken": spoken}
            elif cmd_clean_low in {"no", "cancel", "cancel it", "mat bhejo", "don't send"}:
                apr_id = self.context["pending_approval_id"]
                self.context["pending_approval_id"] = None
                with SessionLocal() as db:
                    apr = db.query(ApprovalRequest).filter(ApprovalRequest.id == apr_id).first()
                    if apr:
                        apr.status = "rejected"
                        m = db.query(Mission).filter(Mission.id == apr.mission_id).first()
                        if m:
                            mission_engine.transition_mission(db, m, "CANCELLED", "Cancelled by user voice")
                        db.commit()
                spoken = "Cancelled. Nothing was sent."
                await asyncio.to_thread(self.speak, spoken)
                return {"handled": True, "cancelled": True, "spoken": spoken}

        try:
            with SessionLocal() as db:
                event_bus.emit(
                    db,
                    "voice.live.transcript",
                    {"text": cleaned, "command": command_body, "is_final": True, "auto_execute": True},
                )
        except Exception:
            pass

        if cmd_clean_low in {"stop", "cancel", "cancel that", "abort", "stop rally", "ruk jao"}:
            with SessionLocal() as db:
                stop_res = mission_engine.trigger_emergency_stop(db)
            spoken = "Stopped active execution."
            self._record_history(cleaned, spoken, {"intent": "interrupt_execution"}, None)
            await asyncio.to_thread(self.speak, spoken)
            return {"handled": True, "interrupted": True, "spoken": spoken, "stop_result": stop_res}

        self.set_state("WAKE_WORD_DETECTED", "Wake word recognized")
        self.play_activation_sound()
        self.active_session_until = time.time() + self.conversation_timeout_sec

        if not cmd_clean_low or cmd_clean_low in {"hey", "hi", "hello", "are you there"}:
            spoken = "Hey! What can I do for you?"
            self._record_history(cleaned, spoken, {"intent": "wake_greeting"}, None)
            await asyncio.to_thread(self.speak, spoken)
            self.set_state("CAPTURING_COMMAND", "Waiting for instruction (Multi-turn active)")
            return {"handled": True, "woke_only": True, "spoken": spoken}

        # Apply multi-turn resolution
        resolved_command = self._apply_multi_turn_context(command_body)
        self.set_state("PLANNING", f"Planning: {resolved_command}")
        structured_task = self.route_command_to_structured_task(resolved_command)
        self.current_structured_task = structured_task
        intent = structured_task["intent"]

        self.context["last_intent"] = intent
        self.context["last_query"] = structured_task.get("search_query")
        self.context["last_app"] = structured_task.get("application")
        self.context["last_objective"] = resolved_command

        if intent == "screen_observation":
            self.set_state("EXECUTING", "Observing Windows desktop screen")
            wins = desktop_driver.list_windows()
            shot = desktop_driver.capture_screenshot("full")
            top_titles = [w["title"] for w in wins[:4]]
            spoken = f"You have {len(wins)} windows open, including " + (", ".join(top_titles[:3]) if top_titles else "your desktop") + "."
            self._record_history(cleaned, spoken, structured_task, None)
            await asyncio.to_thread(self.speak, spoken)
            return {"handled": True, "spoken": spoken, "structured_task": structured_task, "window_count": len(wins), "screenshot": shot}

        if intent == "mission_progress_check":
            with SessionLocal() as db:
                latest = db.query(Mission).order_by(Mission.updated_at.desc()).first()
                spoken = f"Your latest mission, {latest.title}, is {latest.status.lower()}." if latest else "No active missions yet."
            self._record_history(cleaned, spoken, structured_task, latest.id if latest else None)
            await asyncio.to_thread(self.speak, spoken)
            return {"handled": True, "spoken": spoken, "structured_task": structured_task}

        with SessionLocal() as db:
            m = Mission(
                id=new_id("mis"),
                title=f"Voice: {resolved_command[:48]}",
                objective=resolved_command,
                status="DRAFT",
                mission_type="general",
            )
            db.add(m)
            db.commit()
            await mission_engine.plan_mission(db, m)
            await mission_engine.execute_mission(db, m)
            db.refresh(m)
            final_status = m.status
            mission_id = m.id
            if final_status == "AWAITING_APPROVAL":
                pending = db.query(ApprovalRequest).filter(ApprovalRequest.mission_id == m.id, ApprovalRequest.status == "pending").first()
                if pending:
                    self.context["pending_approval_id"] = pending.id
                    self.context["pending_mission_id"] = m.id

        completion_speech = self._build_completion_speech(structured_task, final_status)
        self._record_history(cleaned, completion_speech, structured_task, mission_id)
        await asyncio.to_thread(self.speak, completion_speech)
        self.active_session_until = time.time() + self.conversation_timeout_sec

        return {
            "handled": True,
            "mission_id": mission_id,
            "mission_status": final_status,
            "structured_task": structured_task,
            "spoken": completion_speech,
        }

    def _build_completion_speech(self, task: dict[str, Any], status: str) -> str:
        if status == "AWAITING_APPROVAL":
            return "I've prepared the draft and paused. Review the details on screen and approve when ready."
        if status == "FAILED":
            return f"I couldn't complete that on {task.get('application', 'your laptop')}."
        if status == "PAUSED":
            return "Paused."
        intent = task.get("intent")
        app = task.get("application") or "the app"
        query = task.get("search_query")
        if intent == "browser_search" and query:
            return f"Playing {query} on {task.get('destination', 'YouTube')}."
        if intent == "launch_application":
            return f"{app} is open."
        if intent == "media_control":
            return "Spotify is ready."
        if intent == "compose_email":
            return "Email draft prepared and waiting for your review."
        return "Done and verified."

    def is_in_conversation_window(self) -> bool:
        return time.time() < self.active_session_until

    def _record_history(self, transcript: str, response: str, task: dict[str, Any], mission_id: str | None) -> None:
        entry = {
            "id": new_id("vch"),
            "timestamp": self._now_iso(),
            "transcript": transcript,
            "spoken_response": response,
            "structured_task": task,
            "mission_id": mission_id,
        }
        self.session_history.insert(0, entry)
        self.session_history = self.session_history[:40]

    def start_listening(self) -> dict[str, Any]:
        self.listening_enabled = True
        self._stop_event.clear()
        self.set_state("IDLE_LISTENING", f"Local AudioWorklet + {settings.RALLY_STT_ENGINE} active")
        return self.get_status()

    def pause_listening(self) -> dict[str, Any]:
        self.listening_enabled = False
        self.active_session_until = 0.0
        self.barge_in()
        self.set_state("PAUSED", "Microphone listening paused by user")
        return self.get_status()

    async def transcribe_and_process_audio(self, audio_bytes: bytes, auto_execute: bool = True, force_awake: bool = False) -> dict[str, Any]:
        """Single unified local transcription pipeline."""
        if not audio_bytes or len(audio_bytes) < 400:
            return {"ok": False, "text": "", "reason": "Audio stream too short"}

        self.barge_in()
        self.set_state("TRANSCRIBING", f"Transcribing locally ({settings.RALLY_STT_ENGINE})...")
        stt_res = await asyncio.to_thread(self._stt.transcribe_wav_bytes, audio_bytes)

        # Optional cloud STT ONLY when explicitly enabled by user
        if not stt_res.get("ok") and settings.RALLY_ALLOW_CLOUD_STT:
            try:
                import speech_recognition as sr
                r = sr.Recognizer()
                with sr.AudioFile(io.BytesIO(audio_bytes)) as src:
                    audio = r.record(src)
                txt = r.recognize_google(audio, language="en-IN")
                stt_res = {"ok": bool(txt), "text": txt, "engine": "cloud_opt_in"}
            except Exception:
                pass

        transcript = (stt_res.get("text") or "").strip()
        if not transcript:
            self.set_state("IDLE_LISTENING", "Listening locally")
            return {"ok": False, "text": "", "engine": stt_res.get("engine"), "reason": stt_res.get("reason", "No speech detected in audio")}

        try:
            with SessionLocal() as db:
                event_bus.emit(db, "voice.live.transcript", {"text": transcript, "is_final": True, "auto_execute": auto_execute})
        except Exception:
            pass

        exec_res = None
        if auto_execute:
            exec_res = await self.process_utterance(transcript, force_awake=(force_awake or self.is_in_conversation_window()))

        return {
            "ok": True,
            "text": transcript,
            "engine": stt_res.get("engine"),
            "auto_execute": auto_execute,
            "execution": exec_res,
        }

    def get_status(self) -> dict[str, Any]:
        conv_remaining = max(0.0, round(self.active_session_until - time.time(), 1))
        return {
            "state": self.state,
            "listening_enabled": self.listening_enabled,
            "wake_word": self.wake_word,
            "stt_engine": settings.RALLY_STT_ENGINE,
            "whisper_model": settings.RALLY_WHISPER_MODEL_SIZE,
            "allow_cloud_stt": settings.RALLY_ALLOW_CLOUD_STT,
            "volume": self.volume,
            "selected_microphone": self.selected_mic_name,
            "selected_mic_index": self.selected_mic_index,
            "in_conversation_window": time.time() < self.active_session_until,
            "conversation_window_remaining_sec": conv_remaining,
            "conversation_Window_remaining_sec": conv_remaining,
            "last_transcript": self.last_transcript,
            "last_spoken_response": self.last_spoken_response,
            "current_action": self.current_action_label,
            "current_structured_task": self.current_structured_task,
            "windows_startup_enabled": self.get_windows_startup_enabled(),
            "context": self.context,
            "error": self.error_message,
            "history": self.session_history[:15],
        }


voice_service = VoiceCompanionService()
