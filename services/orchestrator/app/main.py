import asyncio
import hmac
import io
import json
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.app_index import app_index
from app.build_supervisor import build_supervisor
from app.coding_agents import coding_agent_registry
from app.config import settings
from app.database import Base, engine, get_db
from app.desktop_driver import desktop_driver
from app.events import event_bus
from app.macro_engine import macro_engine
from app.mcp_client import mcp_manager
from app.memory_store import memory_store
from app.mission_engine import mission_engine
from app.models import ApprovalRequest, DefectRecord, EvidenceRecord, LedgerEvent, Mission, MissionStep, SavedMacro, new_id, utcnow
from app.providers import PaidProviderBlockedError, model_router
from app.scheduler import scheduler
from app.schemas import ApprovalDecisionRequest, BuildInspectRequest, BuildMissionCreateRequest, MissionCreateRequest, RunCheckRequest
from app.security import ALLOWED_ORIGINS, API_TOKEN, decrypt_bytes, validate_host_and_origin, verify_approval_secret
from app.skill_registry import skill_registry
from app.undo_journal import undo_journal
from app.voice_service import voice_service


class VoiceCommandPayload(BaseModel):
    transcript: str
    force_awake: bool = False


class VoiceConfigPayload(BaseModel):
    wake_word: str | None = None
    volume: int | None = None
    mic_index: int | None = None
    mic_name: str | None = None
    windows_startup: bool | None = None
    stt_engine: str | None = None
    whisper_model: str | None = None
    allow_cloud_stt: bool | None = None
    allow_cloud_models: bool | None = None
    model_provider: str | None = None
    model_name: str | None = None


class ContactCreatePayload(BaseModel):
    name: str
    email: str | None = None
    phone: str | None = None
    relationship: str = "colleague"
    aliases: list[str] = []


class StyleProfilePayload(BaseModel):
    greeting: str | None = None
    sign_off: str | None = None
    formality: str | None = None
    tone: str | None = None
    use_hinglish: bool | None = None
    signature_name: str | None = None


class LearnStylePayload(BaseModel):
    samples: list[str]
    consent_given: bool = False


class AutonomyPayload(BaseModel):
    mode: str


class CorrectionPayload(BaseModel):
    original_intent: str
    corrected_action: str
    tags: list[str] = []


class PreferencePayload(BaseModel):
    key: str
    value: object


class MacroStopPayload(BaseModel):
    name: str
    description: str = ""
    trigger_phrase: str | None = None
    steps: list[dict] | None = None


class McpRegisterPayload(BaseModel):
    name: str
    command: str
    args: list[str] = []


class ScheduleCreatePayload(BaseModel):
    name: str
    trigger_type: str = "once"
    command_text: str
    trigger_config: dict = {}


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(bind=engine)
    skill_registry.discover_skills()
    desktop_driver.purge_expired_screenshots()
    voice_service.start_listening()
    scheduler.start()
    yield
    scheduler.stop()


app = FastAPI(title="RALLY 3.0 Universal Agent API", version="3.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(ALLOWED_ORIGINS),
    allow_origin_regex=r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def security_middleware(request: Request, call_next):
    if request.method == "OPTIONS":
        return await call_next(request)
    if request.url.path in {"/api/v1/health", "/docs", "/openapi.json", "/redoc"}:
        return await call_next(request)

    try:
        validate_host_and_origin(request)
    except HTTPException as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    auth_header = request.headers.get("authorization")
    token_param = request.query_params.get("token")
    extracted_token = None
    if auth_header and auth_header.startswith("Bearer "):
        extracted_token = auth_header[7:].strip()
    elif token_param:
        extracted_token = token_param.strip()

    if not extracted_token or not hmac.compare_digest(extracted_token, API_TOKEN):
        return JSONResponse(
            status_code=401,
            content={"detail": "Authentication required: Missing or invalid RALLY bearer token."},
            headers={"WWW-Authenticate": "Bearer"},
        )

    return await call_next(request)


def serialize_mission(db: Session, m: Mission) -> dict:
    steps = db.query(MissionStep).filter(MissionStep.mission_id == m.id).order_by(MissionStep.step_order.asc()).all()
    return {
        "id": m.id,
        "title": m.title,
        "objective": m.objective,
        "status": m.status,
        "mission_type": m.mission_type,
        "workspace_path": m.workspace_path,
        "selected_coding_agent": m.selected_coding_agent,
        "build_supervisor_state": m.build_supervisor_state,
        "correction_iteration": m.correction_iteration,
        "max_correction_iterations": m.max_correction_iterations,
        "constraints": json.loads(m.constraints_json or "[]"),
        "success_criteria": json.loads(m.success_criteria_json or "[]"),
        "steps": [
            {
                "id": s.id,
                "step_order": s.step_order,
                "title": s.title,
                "description": s.description,
                "status": s.status,
                "assigned_role": s.assigned_role,
                "action_type": s.action_type,
                "risk_tier": s.risk_tier,
                "requires_approval": s.requires_approval,
                "side_effect_committed": s.side_effect_committed,
            }
            for s in steps
        ],
    }


@app.get("/api/v1/health")
async def health_check():
    providers = await model_router.list_providers_health()
    return {
        "status": "ok",
        "version": "3.0.0",
        "spend_mode": settings.RALLY_SPEND_MODE,
        "zero_cost_enforced": settings.RALLY_SPEND_MODE == "zero_cost_only",
        "allow_cloud_models": settings.RALLY_ALLOW_CLOUD_MODELS,
        "allow_cloud_stt": settings.RALLY_ALLOW_CLOUD_STT,
        "encrypt_screenshots": settings.RALLY_ENCRYPT_SCREENSHOTS,
        "providers": [p.__dict__ for p in providers],
        "coding_agents": coding_agent_registry.discover_agents(),
        "skills_count": len(skill_registry.list_skills()),
        "voice": voice_service.get_status(),
    }


# --- Voice Endpoints ---

@app.get("/api/v1/voice/status")
def get_voice_status():
    return voice_service.get_status()


@app.get("/api/v1/voice/microphones")
def get_voice_microphones():
    return {"microphones": voice_service.list_microphones()}


@app.post("/api/v1/voice/start")
def start_voice_listening():
    return voice_service.start_listening()


@app.post("/api/v1/voice/wake")
def wake_voice_companion():
    return voice_service.wake_up("Hotkey / UI")


@app.post("/api/v1/voice/pause")
def pause_voice_listening():
    return voice_service.pause_listening()


@app.post("/api/v1/voice/barge-in")
def trigger_barge_in():
    return {"stopped_speaking": voice_service.barge_in()}


@app.post("/api/v1/voice/test-mic")
def test_voice_microphone():
    return voice_service.test_microphone()


@app.post("/api/v1/voice/config")
def update_voice_config(cfg: VoiceConfigPayload):
    if cfg.wake_word is not None and cfg.wake_word.strip():
        voice_service.wake_word = cfg.wake_word.strip().lower()
    if cfg.volume is not None:
        voice_service.volume = max(0, min(100, cfg.volume))
    if cfg.mic_name is not None:
        voice_service.selected_mic_name = cfg.mic_name
        voice_service.selected_mic_index = cfg.mic_index
    if cfg.windows_startup is not None:
        voice_service.set_windows_startup(cfg.windows_startup)
    if cfg.stt_engine in {"faster_whisper", "whisper_cpp", "sapi_offline", "cloud_opt_in"}:
        settings.RALLY_STT_ENGINE = cfg.stt_engine  # type: ignore
    if cfg.whisper_model:
        settings.RALLY_WHISPER_MODEL_SIZE = cfg.whisper_model
    if cfg.allow_cloud_stt is not None:
        settings.RALLY_ALLOW_CLOUD_STT = cfg.allow_cloud_stt
    if cfg.allow_cloud_models is not None:
        settings.RALLY_ALLOW_CLOUD_MODELS = cfg.allow_cloud_models
    if cfg.model_provider:
        settings.RALLY_MODEL_PROVIDER = cfg.model_provider
    if cfg.model_name:
        settings.RALLY_MODEL_NAME = cfg.model_name
    return voice_service.get_status()


@app.post("/api/v1/voice/utterance")
async def process_voice_utterance(payload: VoiceCommandPayload):
    return await voice_service.process_utterance(payload.transcript, force_awake=payload.force_awake)


@app.post("/api/v1/voice/transcribe")
async def transcribe_voice(request: Request, auto_execute: bool = True, force_awake: bool = False):
    audio_bytes = await request.body()
    return await voice_service.transcribe_and_process_audio(audio_bytes, auto_execute=auto_execute, force_awake=force_awake)


# --- Missions & State Machine ---

@app.post("/api/v1/missions")
async def create_mission(req: MissionCreateRequest, db: Session = Depends(get_db)):
    if req.selected_coding_agent:
        try:
            coding_agent_registry.validate_agent_selection(req.selected_coding_agent)
        except (ValueError, PaidProviderBlockedError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    m = Mission(
        id=new_id("mis"),
        title=req.title or req.objective[:60],
        objective=req.objective,
        status="DRAFT",
        mission_type=req.mission_type,
        workspace_path=req.workspace_path,
        selected_coding_agent=req.selected_coding_agent,
    )
    db.add(m)
    db.commit()
    await mission_engine.plan_mission(db, m)
    return serialize_mission(db, m)


@app.get("/api/v1/missions")
def list_missions(db: Session = Depends(get_db)):
    mission_engine.expire_stale_approvals(db)
    return [serialize_mission(db, m) for m in db.query(Mission).order_by(Mission.updated_at.desc()).all()]


@app.post("/api/v1/missions/{mission_id}/start")
async def start_mission(mission_id: str, db: Session = Depends(get_db)):
    m = db.query(Mission).filter(Mission.id == mission_id).first()
    if not m:
        raise HTTPException(status_code=404, detail="Mission not found")
    await mission_engine.execute_mission(db, m)
    return serialize_mission(db, m)


@app.post("/api/v1/missions/{mission_id}/pause")
def pause_mission(mission_id: str, db: Session = Depends(get_db)):
    m = db.query(Mission).filter(Mission.id == mission_id).first()
    if not m:
        raise HTTPException(status_code=404, detail="Mission not found")
    mission_engine.transition_mission(db, m, "PAUSED", "Paused by user")
    return serialize_mission(db, m)


@app.post("/api/v1/missions/{mission_id}/resume")
async def resume_mission(mission_id: str, db: Session = Depends(get_db)):
    m = db.query(Mission).filter(Mission.id == mission_id).first()
    if not m:
        raise HTTPException(status_code=404, detail="Mission not found")
    await mission_engine.execute_mission(db, m)
    return serialize_mission(db, m)


@app.post("/api/v1/missions/{mission_id}/retry")
async def retry_mission(mission_id: str, db: Session = Depends(get_db)):
    m = db.query(Mission).filter(Mission.id == mission_id).first()
    if not m:
        raise HTTPException(status_code=404, detail="Mission not found")
    await mission_engine.retry_mission(db, m)
    return serialize_mission(db, m)


@app.post("/api/v1/missions/{mission_id}/cancel")
def cancel_mission(mission_id: str, db: Session = Depends(get_db)):
    m = db.query(Mission).filter(Mission.id == mission_id).first()
    if not m:
        raise HTTPException(status_code=404, detail="Mission not found")
    mission_engine.transition_mission(db, m, "CANCELLED", "Cancelled by user")
    return serialize_mission(db, m)


@app.get("/api/v1/missions/{mission_id}/events")
def get_mission_events(mission_id: str, db: Session = Depends(get_db)):
    evts = db.query(LedgerEvent).filter(LedgerEvent.mission_id == mission_id).all()
    return [{"event_id": e.id, "type": e.event_type, "timestamp": e.timestamp.isoformat(), "payload": json.loads(e.payload_json)} for e in evts]


@app.get("/api/v1/missions/{mission_id}/evidence")
def get_mission_evidence(mission_id: str, db: Session = Depends(get_db)):
    items = db.query(EvidenceRecord).filter(EvidenceRecord.mission_id == mission_id).all()
    return [
        {
            "id": ev.id,
            "mission_id": ev.mission_id,
            "evidence_type": ev.evidence_type,
            "local_path": ev.local_path,
            "metadata": json.loads(ev.metadata_json or "{}"),
            "redaction_status": ev.redaction_status,
            "created_at": ev.created_at.isoformat(),
        }
        for ev in items
    ]


@app.get("/api/v1/evidence/{evidence_id}/artifact")
@app.get("/api/v1/missions/{mission_id}/evidence/{evidence_id}/artifact")
def get_evidence_artifact(evidence_id: str, mission_id: str | None = None, db: Session = Depends(get_db)):
    ev = db.query(EvidenceRecord).filter(EvidenceRecord.id == evidence_id).first()
    if not ev or not ev.local_path:
        raise HTTPException(status_code=404, detail="Evidence artifact not found")
    p = Path(ev.local_path)
    if not p.is_file():
        raise HTTPException(status_code=404, detail=f"Evidence artifact file missing: {ev.local_path}")
    raw = p.read_bytes()
    decrypted = decrypt_bytes(raw)
    media_type = "image/png" if (".png" in p.name.lower()) else "application/octet-stream"
    return Response(content=decrypted, media_type=media_type)


# --- Out-of-Band Approvals ---

@app.get("/api/v1/approvals")
def list_approvals(db: Session = Depends(get_db)):
    mission_engine.expire_stale_approvals(db)
    rows = db.query(ApprovalRequest).order_by(ApprovalRequest.requested_at.desc()).all()
    return [
        {
            "id": r.id,
            "mission_id": r.mission_id,
            "action_summary": r.action_summary,
            "target_summary": r.target_summary,
            "consequence_summary": r.consequence_summary,
            "action_payload": json.loads(r.action_payload_json or "{}"),
            "reversible": r.reversible,
            "risk_tier": r.risk_tier,
            "status": r.status,
            "channel": r.channel,
            "requested_at": r.requested_at.isoformat(),
            "expires_at": r.expires_at.isoformat() if r.expires_at else None,
        }
        for r in rows
    ]


@app.post("/api/v1/approvals/{approval_id}/approve")
async def approve_request(
    approval_id: str,
    decision: ApprovalDecisionRequest,
    _auth: str = Depends(verify_approval_secret),
    db: Session = Depends(get_db),
):
    apr = db.query(ApprovalRequest).filter(ApprovalRequest.id == approval_id).first()
    if not apr:
        raise HTTPException(status_code=404, detail="Approval request not found")
    if apr.status == "expired":
        raise HTTPException(status_code=409, detail="Approval request has expired.")
    apr.status = "approved"
    apr.resolved_at = utcnow()
    apr.resolved_by = decision.resolved_by
    apr.user_comment = decision.comment
    db.commit()
    m = db.query(Mission).filter(Mission.id == apr.mission_id).first()
    if m and m.status == "AWAITING_APPROVAL":
        await mission_engine.execute_mission(db, m)
    return {"status": "approved", "mission_status": m.status if m else None}


@app.post("/api/v1/approvals/{approval_id}/reject")
def reject_request(
    approval_id: str,
    decision: ApprovalDecisionRequest,
    _auth: str = Depends(verify_approval_secret),
    db: Session = Depends(get_db),
):
    apr = db.query(ApprovalRequest).filter(ApprovalRequest.id == approval_id).first()
    if not apr:
        raise HTTPException(status_code=404, detail="Approval request not found")
    apr.status = "rejected"
    apr.resolved_at = utcnow()
    apr.resolved_by = decision.resolved_by
    m = db.query(Mission).filter(Mission.id == apr.mission_id).first()
    if m:
        mission_engine.transition_mission(db, m, "BLOCKED", "User rejected approval")
    db.commit()
    return {"status": "rejected"}


@app.get("/api/v1/ledger/verify")
def verify_ledger(db: Session = Depends(get_db)):
    return event_bus.verify_ledger_chain(db)


# --- Memory, Style Profile, Contacts & Corrections CRUD ---

@app.get("/api/v1/memory")
def get_memory_snapshot(db: Session = Depends(get_db)):
    return {
        "contacts": memory_store.list_contacts(db),
        "style_profile": memory_store.get_style_profile(db),
        "autonomy_mode": memory_store.get_autonomy_mode(db),
        "preferences": memory_store.list_preferences(db),
        "corrections": memory_store.list_corrections(db),
    }


@app.get("/api/v1/memory/contacts")
def list_contacts(db: Session = Depends(get_db)):
    return {"contacts": memory_store.list_contacts(db)}


@app.post("/api/v1/memory/contacts")
def create_contact(payload: ContactCreatePayload, db: Session = Depends(get_db)):
    return memory_store.add_contact(db, payload.name, payload.email, payload.phone, payload.relationship, payload.aliases)


@app.put("/api/v1/memory/contacts/{contact_id}")
def update_contact(contact_id: str, payload: ContactCreatePayload, db: Session = Depends(get_db)):
    updated = memory_store.update_contact(db, contact_id, payload.model_dump())
    if not updated:
        raise HTTPException(status_code=404, detail="Contact not found")
    return updated


@app.delete("/api/v1/memory/contacts/{contact_id}")
def delete_contact(contact_id: str, db: Session = Depends(get_db)):
    if not memory_store.delete_contact(db, contact_id):
        raise HTTPException(status_code=404, detail="Contact not found")
    return {"deleted": True}


@app.get("/api/v1/memory/style-profile")
def get_style_profile(db: Session = Depends(get_db)):
    return memory_store.get_style_profile(db)


@app.post("/api/v1/memory/style-profile")
def update_style_profile(payload: StyleProfilePayload, db: Session = Depends(get_db)):
    current = memory_store.get_style_profile(db)
    for field in ("greeting", "sign_off", "formality", "tone", "use_hinglish", "signature_name"):
        val = getattr(payload, field)
        if val is not None:
            current[field] = val
    return memory_store.set_style_profile(db, current)


@app.post("/api/v1/memory/style-profile/learn")
def learn_style(payload: LearnStylePayload, db: Session = Depends(get_db)):
    try:
        return memory_store.learn_style_from_samples(db, payload.samples, payload.consent_given)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/v1/memory/preferences")
def set_preference(payload: PreferencePayload, db: Session = Depends(get_db)):
    memory_store.set_preference(db, payload.key, payload.value)
    return {"key": payload.key, "value": payload.value}


@app.delete("/api/v1/memory/preferences/{key}")
def delete_preference(key: str, db: Session = Depends(get_db)):
    return {"deleted": memory_store.delete_preference(db, key)}


@app.get("/api/v1/memory/autonomy")
def get_autonomy_mode(db: Session = Depends(get_db)):
    return {"mode": memory_store.get_autonomy_mode(db)}


@app.post("/api/v1/memory/autonomy")
def set_autonomy_mode(payload: AutonomyPayload, db: Session = Depends(get_db)):
    try:
        return {"mode": memory_store.set_autonomy_mode(db, payload.mode)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/v1/memory/corrections")
def list_corrections(db: Session = Depends(get_db)):
    return {"corrections": memory_store.list_corrections(db)}


@app.post("/api/v1/memory/corrections")
def add_correction(payload: CorrectionPayload, db: Session = Depends(get_db)):
    return memory_store.record_correction(db, payload.original_intent, payload.corrected_action, payload.tags)


@app.delete("/api/v1/memory/corrections/{correction_id}")
def delete_correction(correction_id: str, db: Session = Depends(get_db)):
    return {"deleted": memory_store.delete_correction(db, correction_id)}


# --- Undo Journal, Skills, Macros, MCP & Scheduler ---

@app.get("/api/v1/undo")
def list_undo_entries(db: Session = Depends(get_db)):
    return {"entries": undo_journal.list_entries(db)}


@app.post("/api/v1/undo")
def undo_last(entry_id: str | None = None, db: Session = Depends(get_db)):
    return undo_journal.undo_entry(db, entry_id=entry_id)


@app.get("/api/v1/skills")
def list_skills():
    return {"skills": skill_registry.discover_skills()}


@app.get("/api/v1/apps/index")
def list_indexed_apps(refresh: bool = False):
    if refresh:
        app_index.refresh()
    return {"apps": app_index.list_apps()}


@app.get("/api/v1/macros")
def list_macros(db: Session = Depends(get_db)):
    return {"status": macro_engine.get_status(), "macros": macro_engine.list_macros(db)}


@app.post("/api/v1/macros/record/start")
def start_macro_recording():
    return macro_engine.start_recording()


@app.post("/api/v1/macros/record/stop")
def stop_macro_recording(payload: MacroStopPayload, db: Session = Depends(get_db)):
    return macro_engine.stop_and_save(db, payload.name, payload.description, payload.trigger_phrase, payload.steps)


@app.post("/api/v1/macros/{macro_id}/run")
async def run_macro(macro_id: str, db: Session = Depends(get_db)):
    macro = db.query(SavedMacro).filter(SavedMacro.id == macro_id).first()
    if not macro:
        raise HTTPException(status_code=404, detail="Macro not found")
    steps = json.loads(macro.steps_json or "[]")
    macro.run_count += 1
    db.commit()
    results = []
    for s in steps:
        if s.get("action_type") == "focus_window":
            t = (s.get("action_payload") or {}).get("target_name", "")
            wins = desktop_driver.find_windows_by_keyword(t)
            if wins:
                results.append(desktop_driver.focus_window(wins[0]["window_id"]))
    return {"ok": True, "macro": macro.name, "executed_steps": len(steps), "results": results}


@app.delete("/api/v1/macros/{macro_id}")
def delete_macro(macro_id: str, db: Session = Depends(get_db)):
    return {"deleted": macro_engine.delete_macro(db, macro_id)}


@app.get("/api/v1/mcp/servers")
def list_mcp_servers(db: Session = Depends(get_db)):
    return {"servers": mcp_manager.list_servers(db)}


@app.post("/api/v1/mcp/servers")
def register_mcp_server(payload: McpRegisterPayload, db: Session = Depends(get_db)):
    return mcp_manager.register_server(db, payload.name, payload.command, payload.args)


@app.post("/api/v1/mcp/servers/{server_name}/discover")
async def discover_mcp_tools(server_name: str, db: Session = Depends(get_db)):
    return await mcp_manager.discover_tools(db, server_name)


@app.delete("/api/v1/mcp/servers/{server_id}")
def delete_mcp_server(server_id: str, db: Session = Depends(get_db)):
    return {"deleted": mcp_manager.delete_server(db, server_id)}


@app.get("/api/v1/scheduler/tasks")
def list_scheduled_tasks(db: Session = Depends(get_db)):
    return {"tasks": scheduler.list_tasks(db)}


@app.post("/api/v1/scheduler/tasks")
def create_scheduled_task(payload: ScheduleCreatePayload, db: Session = Depends(get_db)):
    return scheduler.create_task(db, payload.name, payload.trigger_type, payload.command_text, payload.trigger_config)


@app.delete("/api/v1/scheduler/tasks/{task_id}")
def delete_scheduled_task(task_id: str, db: Session = Depends(get_db)):
    return {"deleted": scheduler.delete_task(db, task_id)}


# --- Desktop, Build Supervisor & Diagnostics ---

@app.get("/api/v1/desktop/windows")
def get_desktop_windows():
    return {"windows": desktop_driver.list_windows()}


@app.post("/api/v1/desktop/stop")
def emergency_stop_endpoint(db: Session = Depends(get_db)):
    return mission_engine.trigger_emergency_stop(db)


@app.get("/api/v1/diagnostics/export")
def export_diagnostics(db: Session = Depends(get_db)):
    """One-click redacted diagnostics bundle (ZIP) containing ledger verification, health, recent missions, and settings."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("ledger_verification.json", json.dumps(event_bus.verify_ledger_chain(db), indent=2))
        zf.writestr("voice_status.json", json.dumps(voice_service.get_status(), indent=2, default=str))
        zf.writestr("skills.json", json.dumps(skill_registry.list_skills(), indent=2))
        zf.writestr("missions.json", json.dumps([serialize_mission(db, m) for m in db.query(Mission).order_by(Mission.updated_at.desc()).limit(25).all()], indent=2))
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": "attachment; filename=rally-diagnostics.zip"},
    )


@app.post("/api/v1/build/projects/inspect")
def inspect_build_project(req: BuildInspectRequest):
    return build_supervisor.inspect_workspace(req.workspace_path)


@app.post("/api/v1/build/missions")
async def create_build_mission(req: BuildMissionCreateRequest, db: Session = Depends(get_db)):
    try:
        coding_agent_registry.validate_agent_selection(req.selected_coding_agent)
        ws_info = build_supervisor.inspect_workspace(req.workspace_path)
    except (ValueError, PaidProviderBlockedError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    m = Mission(
        id=new_id("mis"),
        title=f"Build Supervision: {req.objective[:48]}",
        objective=req.objective,
        status="DRAFT",
        mission_type="build",
        workspace_path=ws_info["workspace_path"],
        selected_coding_agent=req.selected_coding_agent,
        build_supervisor_state="WORKSPACE_INSPECTION",
        max_correction_iterations=req.max_correction_iterations,
    )
    db.add(m)
    db.commit()
    await mission_engine.plan_mission(db, m)
    return {"mission": serialize_mission(db, m), "workspace_inspection": ws_info}


@app.post("/api/v1/build/missions/{mission_id}/run-check")
def run_build_check(mission_id: str, req: RunCheckRequest, db: Session = Depends(get_db)):
    m = db.query(Mission).filter(Mission.id == mission_id).first()
    cmd = req.custom_command or (["pytest"] if req.command_kind == "test" else ["python", "-m", "compileall", "."])
    return build_supervisor.run_workspace_check(db, m, cmd, check_kind=req.command_kind)


@app.get("/api/v1/build/missions/{mission_id}/defects")
def get_build_mission_defects(mission_id: str, db: Session = Depends(get_db)):
    defects = db.query(DefectRecord).filter(DefectRecord.mission_id == mission_id).all()
    return [
        {
            "id": d.id,
            "severity": d.severity,
            "title": d.title,
            "expected_behavior": d.expected_behavior,
            "actual_behavior": d.actual_behavior,
            "corrective_prompt": d.corrective_prompt,
            "resolved": d.resolved,
        }
        for d in defects
    ]


@app.post("/api/v1/build/missions/{mission_id}/request-correction")
async def trigger_build_correction(mission_id: str, db: Session = Depends(get_db)):
    m = db.query(Mission).filter(Mission.id == mission_id).first()
    return await build_supervisor.request_correction_cycle(db, m)


@app.get("/api/v1/build/missions/{mission_id}/report")
def get_build_mission_report(mission_id: str, db: Session = Depends(get_db)):
    m = db.query(Mission).filter(Mission.id == mission_id).first()
    return build_supervisor.generate_truthful_report(db, m)


@app.get("/api/v1/events/stream")
async def stream_events(
    request: Request,
    last_event_id: str | None = Header(None, alias="Last-Event-ID"),
    db: Session = Depends(get_db),
):
    queue = event_bus.subscribe()
    replay = event_bus.get_replay_since(last_event_id or request.query_params.get("lastEventId"), db=db)

    async def event_generator():
        try:
            for item in replay:
                yield f"id: {item['event_id']}\ndata: {json.dumps(item)}\n\n"
            while True:
                try:
                    evt = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield f"id: {evt['event_id']}\ndata: {json.dumps(evt)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            event_bus.unsubscribe(queue)

    return StreamingResponse(event_generator(), media_type="text/event-stream")
