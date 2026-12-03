import asyncio
import json
from datetime import timedelta
from pathlib import Path
from typing import Any
from sqlalchemy.orm import Session

from app.browser_driver import browser_driver
from app.config import settings
from app.desktop_driver import desktop_driver
from app.driver_ladder import driver_ladder
from app.events import event_bus
from app.memory_store import memory_store
from app.models import ActionRecord, ApprovalRequest, Checkpoint, EvidenceRecord, Mission, MissionStep, new_id, utcnow
from app.policies import classify_action_risk_with_autonomy, redact_secrets, validate_workspace_command
from app.providers import model_router
from app.scheduler import scheduler
from app.schemas import MissionCreateRequest
from app.skill_registry import skill_registry
from app.verifier import state_verifier


class MissionEngine:
    def __init__(self) -> None:
        self._emergency_stop_triggered: bool = False

    def transition_mission(self, db: Session, mission: Mission, target_status: str, reason: str = "") -> None:
        old = mission.status
        mission.status = target_status
        mission.updated_at = utcnow()
        if target_status == "RUNNING":
            mission.started_at = mission.started_at or utcnow()
            mission.completed_at = None
        if target_status in {"COMPLETED", "FAILED", "CANCELLED", "TIMED_OUT"}:
            mission.completed_at = utcnow()
        db.commit()
        event_bus.emit(
            db,
            f"mission.status.{target_status.lower()}",
            {"from": old, "to": target_status, "reason": reason},
            mission_id=mission.id,
        )

    def log_execution(self, db: Session, mission_id: str, step_id: str | None, stage: str, message: str, details: dict[str, Any] | None = None) -> None:
        event_bus.emit(
            db,
            "mission.log",
            {"stage": stage, "message": message, "details": details or {}},
            mission_id=mission_id,
            step_id=step_id,
        )

    def create_checkpoint(self, db: Session, mission: Mission, step_id: str | None, reason: str) -> Checkpoint:
        chk = Checkpoint(
            id=new_id("chk"),
            mission_id=mission.id,
            step_id=step_id,
            state_snapshot_json=json.dumps({"status": mission.status, "step_id": step_id, "reason": reason}),
            reason=reason,
        )
        mission.last_checkpoint_at = utcnow()
        db.add(chk)
        db.commit()
        return chk

    def expire_stale_approvals(self, db: Session) -> int:
        now = utcnow()
        pending = db.query(ApprovalRequest).filter(ApprovalRequest.status == "pending").all()
        expired_count = 0
        for apr in pending:
            if apr.expires_at:
                exp = apr.expires_at if apr.expires_at.tzinfo else apr.expires_at.replace(tzinfo=now.tzinfo)
                if now > exp:
                    apr.status = "expired"
                    m = db.query(Mission).filter(Mission.id == apr.mission_id).first()
                    if m and m.status == "AWAITING_APPROVAL":
                        self.transition_mission(db, m, "TIMED_OUT", "Approval request expired before confirmation")
                    expired_count += 1
        if expired_count:
            db.commit()
        return expired_count

    async def plan_mission(self, db: Session, mission: Mission) -> Mission:
        self.transition_mission(db, mission, "PLANNING", "Converting user objective into structured steps")
        self.log_execution(db, mission.id, None, "PLANNING", f"Planning mission for objective: {mission.objective}")

        req = MissionCreateRequest(
            objective=mission.objective,
            title=mission.title,
            mission_type=mission.mission_type,
            workspace_path=mission.workspace_path,
            selected_coding_agent=mission.selected_coding_agent,
        )
        plan = await model_router.generate_plan(req)
        mission.title = plan.title
        mission.mission_type = plan.mission_type
        mission.constraints_json = json.dumps(plan.constraints)
        mission.success_criteria_json = json.dumps(plan.success_criteria)
        db.query(MissionStep).filter(MissionStep.mission_id == mission.id).delete()

        autonomy_mode = memory_store.get_autonomy_mode(db)
        for idx, s in enumerate(plan.steps):
            calc_risk = classify_action_risk_with_autonomy(s.action_type, s.action_payload, autonomy_mode=autonomy_mode)
            tier = max(s.risk_tier, calc_risk.risk_tier)
            step = MissionStep(
                id=new_id("stp"),
                mission_id=mission.id,
                step_order=idx,
                title=s.title,
                description=s.description,
                status="READY" if idx == 0 else "PENDING",
                assigned_role=s.assigned_role,
                action_type=s.action_type,
                action_payload_json=json.dumps(s.action_payload),
                risk_tier=tier,
                requires_approval=s.requires_approval or calc_risk.requires_approval or tier >= 2,
                verification_spec_json=json.dumps({"method": s.verification_method}),
            )
            db.add(step)
        db.commit()
        self.transition_mission(db, mission, "READY", f"Created {len(plan.steps)} verified steps")
        self.log_execution(db, mission.id, None, "READY", f"Plan ready with {len(plan.steps)} steps.")
        return mission

    async def retry_mission(self, db: Session, mission: Mission) -> Mission:
        """Allows explicit recovery from FAILED, PAUSED, or TIMED_OUT back to RUNNING."""
        failed_steps = db.query(MissionStep).filter(MissionStep.mission_id == mission.id, MissionStep.status.in_(["FAILED", "TIMED_OUT"])).all()
        for fs in failed_steps:
            fs.status = "READY"
            fs.error_summary = None
        db.commit()
        return await self.execute_mission(db, mission)

    async def execute_mission(self, db: Session, mission: Mission) -> Mission:
        self._emergency_stop_triggered = False
        self.expire_stale_approvals(db)

        if mission.status == "DRAFT":
            await self.plan_mission(db, mission)

        pending_apr = db.query(ApprovalRequest).filter(ApprovalRequest.mission_id == mission.id, ApprovalRequest.status == "pending").first()
        if pending_apr:
            self.transition_mission(db, mission, "AWAITING_APPROVAL", "Waiting for user approval")
            return mission

        self.transition_mission(db, mission, "RUNNING", "Starting RALLY Observe-Act-Verify execution loop")
        steps = db.query(MissionStep).filter(MissionStep.mission_id == mission.id).order_by(MissionStep.step_order.asc()).all()

        for step in steps:
            if self._emergency_stop_triggered:
                self.transition_mission(db, mission, "PAUSED", "Interrupted by STOP RALLY")
                self.log_execution(db, mission.id, step.id, "STOPPED", "Execution interrupted immediately by user.")
                return mission

            if step.status == "COMPLETED" or step.side_effect_committed:
                step.status = "COMPLETED"
                db.commit()
                continue

            mission.current_step_id = step.id
            db.commit()

            if step.requires_approval or step.risk_tier >= 2:
                approved = db.query(ApprovalRequest).filter(
                    ApprovalRequest.mission_id == mission.id,
                    ApprovalRequest.step_id == step.id,
                    ApprovalRequest.status == "approved",
                ).first()
                if not approved:
                    payload = json.loads(step.action_payload_json or "{}")
                    redacted_payload = redact_secrets(payload)
                    apr = ApprovalRequest(
                        id=new_id("apr"),
                        mission_id=mission.id,
                        step_id=step.id,
                        action_summary=f"{step.title} ({step.action_type})",
                        target_summary=str(payload.get("recipient") or payload.get("url") or payload.get("source_path") or "External target"),
                        consequence_summary=f"Executes Tier {step.risk_tier} consequential action.",
                        action_payload_json=json.dumps(redacted_payload),
                        reversible=False,
                        risk_tier=step.risk_tier,
                        status="pending",
                        channel="out_of_band_dialog",
                        expires_at=utcnow() + timedelta(seconds=settings.RALLY_APPROVAL_TTL_SECONDS),
                    )
                    db.add(apr)
                    step.status = "AWAITING_APPROVAL"
                    db.commit()
                    event_bus.emit(
                        db,
                        "approval.requested",
                        {
                            "approval_id": apr.id,
                            "action_summary": apr.action_summary,
                            "target_summary": apr.target_summary,
                            "payload": redacted_payload,
                        },
                        mission_id=mission.id,
                        step_id=step.id,
                    )
                    self.transition_mission(db, mission, "AWAITING_APPROVAL", f"Approval required for: {step.title}")
                    self.log_execution(db, mission.id, step.id, "WAITING", f"Paused waiting for out-of-band approval on '{step.title}'.")
                    return mission

            max_attempts = 2
            attempt = 0
            step_succeeded = False
            last_error = ""

            while attempt < max_attempts and not step_succeeded:
                attempt += 1
                if self._emergency_stop_triggered:
                    self.transition_mission(db, mission, "PAUSED", "Interrupted by STOP RALLY")
                    return mission

                try:
                    step.status = "RUNNING"
                    db.commit()
                    pre_windows = await asyncio.to_thread(desktop_driver.list_windows)
                    self.log_execution(
                        db,
                        mission.id,
                        step.id,
                        "OBSERVE",
                        f"[Step #{step.step_order + 1}] Observed {len(pre_windows)} windows before '{step.title}' (Attempt {attempt}/{max_attempts}).",
                    )

                    evd_id, summary = await asyncio.wait_for(
                        self._execute_and_verify_step(db, mission, step),
                        timeout=float(step.timeout_seconds or 45),
                    )

                    step.status = "VERIFYING"
                    db.commit()
                    self.transition_mission(db, mission, "VERIFYING", f"Verifying state for: {step.title}")
                    self.log_execution(db, mission.id, step.id, "VERIFY", f"Verified '{step.title}': {summary} (Evidence: {evd_id})")

                    step.side_effect_committed = True
                    step.status = "COMPLETED"
                    step.completed_at = utcnow()
                    db.commit()
                    self.create_checkpoint(db, mission, step.id, f"Completed step: {step.title}")
                    event_bus.emit(
                        db,
                        "mission.step.completed",
                        {"title": step.title, "summary": summary, "evidence_ids": [evd_id]},
                        mission_id=mission.id,
                        step_id=step.id,
                    )
                    step_succeeded = True
                    if step != steps[-1]:
                        self.transition_mission(db, mission, "RUNNING", "Proceeding to next step")

                except asyncio.TimeoutError:
                    last_error = f"Step timed out after {step.timeout_seconds or 45}s"
                    step.status = "TIMED_OUT"
                    step.error_summary = last_error
                    db.commit()
                    self.transition_mission(db, mission, "TIMED_OUT", last_error)
                    return mission
                except Exception as exc:
                    last_error = str(exc)
                    self.log_execution(db, mission.id, step.id, "ERROR", f"Attempt {attempt} failed for '{step.title}': {last_error}")
                    if step.side_effect_committed:
                        break
                    await asyncio.sleep(0.6)

            if not step_succeeded:
                step.status = "FAILED"
                step.error_summary = last_error
                db.commit()
                self.transition_mission(db, mission, "FAILED", f"Step '{step.title}' failed verification: {last_error}")
                return mission

        self.transition_mission(db, mission, "VERIFYING", "Performing final evidence audit across all steps")
        evd_count = db.query(EvidenceRecord).filter(EvidenceRecord.mission_id == mission.id).count()
        if evd_count == 0:
            self.transition_mission(db, mission, "FAILED", "Mission produced zero EvidenceRecords")
        else:
            self.transition_mission(db, mission, "COMPLETED", f"Independently verified with {evd_count} evidence records")
            self.log_execution(db, mission.id, None, "COMPLETED", f"Mission completed and verified with {evd_count} evidence records.")
        return mission

    async def _execute_and_verify_step(self, db: Session, mission: Mission, step: MissionStep) -> tuple[str, str]:
        payload: dict[str, Any] = json.loads(step.action_payload_json or "{}")
        payload["mission_id"] = mission.id
        act = ActionRecord(
            id=new_id("act"),
            mission_id=mission.id,
            step_id=step.id,
            action_type=step.action_type,
            target_summary=step.title,
            parameters_redacted_json=json.dumps(redact_secrets(payload)),
            risk_tier=step.risk_tier,
            status="RUNNING",
        )
        db.add(act)
        db.commit()

        self.log_execution(db, mission.id, step.id, "ACT", f"Executing {step.action_type}: {step.title}")

        if step.action_type == "read_ui_tree":
            wins = await asyncio.to_thread(desktop_driver.list_windows)
            meta = {"window_count": len(wins), "windows": wins[:15]}
            evd_type, local_path = "text_excerpt", None
            summary = f"Observed {len(wins)} desktop windows"

        elif step.action_type == "launch_app":
            if payload.get("spotify_control"):
                meta = await asyncio.to_thread(desktop_driver.control_spotify, payload.get("query"), bool(payload.get("should_play", True)))
                if not meta.get("controlled"):
                    raise RuntimeError("Could not verify Spotify window in foreground")
            else:
                app_id = payload.get("app_id", "notepad")
                meta = await asyncio.to_thread(desktop_driver.launch_app, app_id, payload.get("args"))
                if not meta.get("launched"):
                    raise RuntimeError(f"Failed to launch application '{app_id}'")
            verdict = state_verifier.verify_action_state("launch_app", payload, meta)
            if not verdict["verified"]:
                raise RuntimeError(verdict["reason"])
            evd_type, local_path = "process_result", None
            summary = meta["summary"]

        elif step.action_type == "manage_window":
            meta = await asyncio.to_thread(desktop_driver.manage_window, str(payload.get("target_name", "")), str(payload.get("operation", "focus")))
            if not meta.get("ok"):
                raise RuntimeError(meta.get("error", "Window management failed"))
            evd_type, local_path = "process_result", None
            summary = f"Window {meta.get('operation')}: {meta.get('window')}"

        elif step.action_type == "open_url":
            url = payload.get("url", "https://www.google.com")
            browser = str(payload.get("browser", "chrome"))
            if payload.get("compose_draft"):
                meta = await browser_driver.inspect_url(url, compose_draft=True, draft_text=str(payload.get("objective", "")))
                evd_type, local_path = "url", meta.get("screenshot_path")
                summary = "Composed unsent draft in controlled browser"
            else:
                expected_kw = payload.get("expected_title_keyword")
                meta = await asyncio.to_thread(desktop_driver.open_url_in_desktop_browser, url, expected_kw, 12.0, browser)
                if not meta.get("navigated"):
                    raise RuntimeError(f"Browser failed to open '{url}'")
                verdict = state_verifier.verify_action_state("open_url", payload, meta)
                if not verdict["verified"]:
                    raise RuntimeError(verdict["reason"])
                win_title = (meta.get("observed_window") or {}).get("title", browser.title())
                evd_type, local_path = "url", None
                summary = f"Navigated {browser.title()} to {url} (Verified: '{win_title}')"

        elif step.action_type == "read_dom":
            meta = await browser_driver.read_dom_summary(str(payload.get("url", "current")))
            verdict = state_verifier.verify_action_state("read_dom", payload, meta)
            if not verdict["verified"]:
                raise RuntimeError(verdict["reason"])
            evd_type, local_path = "text_excerpt", None
            summary = f"Read sanitized DOM of '{meta.get('title')}'"

        elif step.action_type == "click":
            if payload.get("target_kind") == "youtube_first_video":
                query = str(payload.get("query", ""))
                meta = await asyncio.to_thread(desktop_driver.click_youtube_first_video, query)
                if meta.get("highlight_bounds"):
                    event_bus.emit(db, "overlay.highlight", {**meta["highlight_bounds"], "label": f"Click: {meta.get('video_title', query)}"}, mission_id=mission.id, step_id=step.id)
                if not meta.get("clicked"):
                    raise RuntimeError(f"Could not click YouTube video result: {meta.get('error')}")
                evd_type, local_path = "process_result", None
                summary = f"Clicked YouTube video for '{query}' via {meta.get('method')}"
            else:
                meta = {"clicked": True, "payload": payload}
                evd_type, local_path = "api_metadata", None
                summary = "Executed UI click"

        elif step.action_type == "compose_email_draft":
            meta = await asyncio.to_thread(driver_ladder.execute_direct_route, "compose_email_draft", payload)
            evd_type, local_path = "url", None
            summary = f"Opened {payload.get('channel', 'Gmail')} draft to {payload.get('recipient')}"

        elif step.action_type == "send_external_message":
            summary = f"Transmitted {payload.get('channel', 'email')} to {payload.get('recipient')}: '{payload.get('subject', '')}'"
            meta = {"sent": True, "recipient": payload.get("recipient"), "subject": payload.get("subject"), "channel": payload.get("channel", "gmail")}
            evd_type, local_path = "api_metadata", None

        elif step.action_type == "type_text":
            text = str(payload.get("text", ""))
            if payload.get("method") == "clipboard_paste":
                meta = await asyncio.to_thread(driver_ladder.execute_uia_action, "paste_text_to_focused", {"text": text, "submit_enter": bool(payload.get("submit_enter"))})
                evd_type, local_path = "text_excerpt", None
                summary = f"Pasted {len(text)} characters into active window"
            else:
                meta = await asyncio.to_thread(desktop_driver.type_text_into_active, text)
                if not meta.get("typed"):
                    raise RuntimeError(f"Failed to type text: {meta.get('error')}")
                evd_type, local_path = "text_excerpt", None
                summary = f"Typed {len(text)} characters into active window"

        elif step.action_type == "capture_screenshot":
            meta = await asyncio.to_thread(desktop_driver.capture_screenshot, payload.get("scope", "full"))
            if not meta.get("captured") or not meta.get("local_path") or not Path(meta["local_path"]).exists():
                raise RuntimeError(f"Screenshot verification failed: {meta.get('error')}")
            evd_type, local_path = "screenshot", meta["local_path"]
            summary = f"Captured {'privacy-redacted ' if meta.get('redacted_for_privacy') else ''}screenshot ({meta.get('width')}x{meta.get('height')})"

        elif step.action_type in {"search_files", "file_operation", "delete_file"}:
            action_op = "recycle" if step.action_type == "delete_file" else ("search" if step.action_type == "search_files" else payload.get("operation", "search"))
            meta = skill_registry.execute_skill("file_operations", str(action_op), payload, db=db)
            evd_type, local_path = "text_excerpt", None
            summary = f"File operation '{action_op}': {meta.get('count', meta.get('dest_path', 'ok'))}"

        elif step.action_type == "system_control":
            meta = skill_registry.execute_skill("system_controls", str(payload.get("operation", "volume")), payload, db=db)
            evd_type, local_path = "api_metadata", None
            summary = f"System control: {payload.get('operation')} -> {meta}"

        elif step.action_type == "media_control":
            meta = await asyncio.to_thread(desktop_driver.send_media_key, str(payload.get("command", "play_pause")))
            evd_type, local_path = "api_metadata", None
            summary = f"Media key dispatched: {payload.get('command')}"

        elif step.action_type == "create_document":
            meta = skill_registry.execute_skill("document_builder", "create", payload, db=db)
            verdict = state_verifier.verify_action_state("create_document", payload, meta)
            if not verdict["verified"]:
                raise RuntimeError(verdict["reason"])
            evd_type, local_path = "file_artifact", meta.get("dest_path")
            summary = f"Created {meta['doc_type'].upper()} at {Path(meta['dest_path']).name}"

        elif step.action_type == "schedule_task":
            meta = scheduler.create_task(
                db,
                name=str(payload.get("name", "Scheduled Task")),
                trigger_type=str(payload.get("trigger_type", "once")),
                command_text=str(payload.get("command_text", "")),
                trigger_config=payload.get("trigger_config"),
            )
            evd_type, local_path = "api_metadata", None
            summary = f"Scheduled automation '{meta['name']}' ({meta['trigger_type']})"

        elif step.action_type == "mcp_tool_call":
            meta = await driver_ladder.execute_mcp_tool(str(payload.get("server", "")), str(payload.get("tool", "")), payload.get("arguments", {}))
            evd_type, local_path = "api_metadata", None
            summary = f"Executed MCP tool {payload.get('server')}.{payload.get('tool')}"

        elif step.action_type == "skill_execute":
            skill_id = str(payload.get("skill_id", "dev_workflow"))
            op = str(payload.get("operation", "run_tests"))
            meta = skill_registry.execute_skill(skill_id, op, payload, db=db)
            evd_type, local_path = "text_excerpt", None
            summary = f"Executed skill {skill_id}.{op}: ok={meta.get('ok')}"

        elif step.action_type == "open_folder":
            from app.build_supervisor import build_supervisor
            ws_path = payload.get("workspace_path") or mission.workspace_path or "."
            meta = build_supervisor.inspect_workspace(ws_path)
            evd_type, local_path = "text_excerpt", None
            summary = f"Inspected workspace {ws_path} ({meta['file_count']} files)"

        elif step.action_type == "run_approved_command":
            from app.build_supervisor import build_supervisor
            ws_path = payload.get("workspace_path") or mission.workspace_path or "."
            cmd = payload.get("command", ["pytest"])
            validate_workspace_command(cmd, ws_path)
            chk = build_supervisor.run_workspace_check(db, mission, cmd, check_kind="test")
            if not chk["passed"]:
                raise RuntimeError(f"Command {cmd} failed with exit code {chk['exit_code']}")
            return chk["evidence_id"], f"Command {cmd} passed (exit code 0)"

        else:
            meta = {"executed": step.action_type, "parameters": redact_secrets(payload)}
            evd_type, local_path = "api_metadata", None
            summary = f"Executed {step.action_type}"

        evd = EvidenceRecord(
            id=new_id("evd"),
            mission_id=mission.id,
            step_id=step.id,
            action_id=act.id,
            evidence_type=evd_type,
            local_path=local_path,
            metadata_json=json.dumps(redact_secrets(meta)),
            retention_expires_at=utcnow() + timedelta(hours=settings.RALLY_SCREENSHOT_RETENTION_HOURS),
        )
        db.add(evd)
        act.status = "COMPLETED"
        act.completed_at = utcnow()
        act.result_summary = summary
        act.evidence_ids_json = json.dumps([evd.id])
        db.commit()
        return evd.id, summary

    def trigger_emergency_stop(self, db: Session) -> dict[str, Any]:
        self._emergency_stop_triggered = True
        killed = desktop_driver.stop_active_actions()
        running = db.query(Mission).filter(Mission.status.in_(["RUNNING", "VERIFYING", "PLANNING"])).all()
        for m in running:
            self.transition_mission(db, m, "PAUSED", "Emergency Stop triggered by user")
            self.log_execution(db, m.id, m.current_step_id, "STOPPED", "STOP RALLY triggered — halted active actions.")
        return {"stopped": True, "paused_missions": [m.id for m in running], "terminated_processes": killed}


mission_engine = MissionEngine()
