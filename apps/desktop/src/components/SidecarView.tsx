import React from "react";
import { rallyApi } from "../api";
import { ApprovalRequest } from "../types";
import { AudioWaveform } from "./AudioWaveform";

interface SidecarViewProps {
  collapsed: boolean;
  onToggleCollapse: (collapsed: boolean) => void;
  voiceStatus: any;
  micVolume: number;
  isListeningLive: boolean;
  voicePhraseInput: string;
  setVoicePhraseInput: (v: string) => void;
  voiceStatusNotice: string | null;
  isSubmitting: boolean;
  pendingApprovals: ApprovalRequest[];
  onSendUtterance: (e: React.FormEvent) => void;
  onWakeVoice: () => void;
  onRefresh: (missionId?: string) => void;
}

const LOOP_STAGES = ["HEAR", "UNDERSTAND", "RESOLVE", "PLAN", "CHECK", "ACT", "VERIFY"];

function mapStateToLoopStage(state: string): string {
  switch (state) {
    case "WAKE_WORD_DETECTED":
    case "CAPTURING_COMMAND":
    case "TRANSCRIBING":
      return "HEAR";
    case "PLANNING":
      return "PLAN";
    case "AWAITING_CONFIRMATION":
      return "CHECK";
    case "EXECUTING":
      return "ACT";
    case "SPEAKING":
      return "VERIFY";
    default:
      return "HEAR";
  }
}

export const SidecarView: React.FC<SidecarViewProps> = ({
  collapsed,
  onToggleCollapse,
  voiceStatus,
  micVolume,
  isListeningLive,
  voicePhraseInput,
  setVoicePhraseInput,
  voiceStatusNotice,
  isSubmitting,
  pendingApprovals,
  onSendUtterance,
  onWakeVoice,
  onRefresh,
}) => {
  const isListening = Boolean(voiceStatus?.listening_enabled);
  const isSpeaking = voiceStatus?.state === "SPEAKING";
  const isExecuting = voiceStatus?.state === "EXECUTING" || voiceStatus?.state === "PLANNING";
  const activeStage = mapStateToLoopStage(voiceStatus?.state || "IDLE_LISTENING");

  if (collapsed) {
    return (
      <div
        onClick={() => {
          (window as any).rallyDesktop?.expandSidecar?.();
          onToggleCollapse(false);
        }}
        title="Expand RALLY 3.0 Sidecar (Ctrl+Alt+R)"
        className="h-full w-full bg-[#090b10]/95 border border-cyan-500/70 hover:border-cyan-300 cursor-pointer rounded-2xl flex flex-col items-center justify-center p-2 shadow-2xl select-none"
      >
        <div className={`h-9 w-9 rounded-full flex items-center justify-center text-xs font-black text-white border border-white/20 ${isSpeaking ? "bg-violet-600" : isExecuting ? "bg-cyan-600" : isListening ? "bg-emerald-600" : "bg-slate-800"}`}>
          R3
        </div>
        <span className="text-[9px] font-mono text-cyan-300 mt-1">{isSpeaking ? "SPEAK" : isExecuting ? "ACT" : isListening ? "LIVE" : "IDLE"}</span>
      </div>
    );
  }

  return (
    <div className="h-full w-full bg-[#090b10]/95 text-slate-100 flex flex-col justify-between border border-slate-800 rounded-2xl select-none overflow-hidden p-3.5 shadow-2xl">
      {/* Header */}
      <div style={{ ["WebkitAppRegion" as any]: "drag" }} className="flex justify-between items-center cursor-move pb-2 border-b border-slate-800/80">
        <div className="flex items-center gap-2">
          <span className={`h-2.5 w-2.5 rounded-full ${isSpeaking ? "bg-violet-400" : isExecuting ? "bg-cyan-400" : isListening ? "bg-emerald-400" : "bg-slate-500"}`} />
          <span className="font-bold text-xs tracking-wide text-slate-100">RALLY <span className="text-cyan-400 font-mono">3.0</span></span>
          <span className="text-[9px] font-mono px-1.5 py-0.5 rounded bg-slate-900 text-slate-300 border border-slate-800">{voiceStatus?.state || "IDLE"}</span>
        </div>
        <div style={{ ["WebkitAppRegion" as any]: "no-drag" }} className="flex items-center gap-1">
          <button onClick={() => (window as any).rallyDesktop?.openDashboard?.()} className="bg-slate-800 hover:bg-slate-700 text-slate-200 px-2 py-0.5 rounded text-[10px]">
            Dashboard
          </button>
          <button
            onClick={() => {
              (window as any).rallyDesktop?.collapseSidecar?.();
              onToggleCollapse(true);
            }}
            className="bg-slate-800 hover:bg-slate-700 text-slate-300 px-1.5 py-0.5 rounded text-[10px]"
          >
            Min
          </button>
          <button onClick={() => rallyApi.emergencyStop().then(() => onRefresh())} className="bg-red-600 hover:bg-red-500 px-2 py-0.5 rounded text-[10px] font-bold text-white">
            STOP
          </button>
        </div>
      </div>

      {/* Thinking Loop Stage Indicator */}
      <div className="flex items-center justify-between gap-0.5 py-1.5 px-1 bg-slate-950/90 border border-slate-800/80 rounded-lg">
        {LOOP_STAGES.map((st) => (
          <span
            key={st}
            className={`text-[8px] font-mono px-1 py-0.5 rounded ${
              st === activeStage && (isListeningLive || isExecuting || isSpeaking)
                ? "bg-cyan-500/20 text-cyan-300 border border-cyan-500/40 font-bold"
                : "text-slate-500"
            }`}
          >
            {st}
          </span>
        ))}
      </div>

      {/* Animated Waveform */}
      <div className="space-y-1">
        <AudioWaveform level={micVolume} active={isListeningLive || isListening} speaking={isSpeaking} />
        <div className="flex justify-between text-[9px] font-mono text-slate-400 px-0.5">
          <span>STT: {voiceStatus?.stt_engine || "faster_whisper"} (Local)</span>
          <span>Mic: {micVolume}%</span>
        </div>
      </div>

      {/* Live Transcript & Spoken Reply */}
      <div className="bg-slate-950/90 border border-slate-800/90 rounded-xl p-2.5 space-y-1.5 min-h-[78px]">
        <div className="text-[11px] flex items-start gap-1.5">
          <span className="text-slate-500 font-mono text-[10px] font-bold">YOU</span>
          <span className="text-slate-200 flex-1 break-words">{voiceStatus?.last_transcript || "Say 'Hey RALLY' or press Ctrl+Alt+Space..."}</span>
        </div>
        {voiceStatus?.last_spoken_response && (
          <div className="text-[11px] flex items-start gap-1.5 border-t border-slate-800/80 pt-1.5">
            <span className="text-emerald-400 font-mono text-[10px] font-bold">RALLY</span>
            <span className="text-emerald-300 flex-1 break-words">{voiceStatus.last_spoken_response}</span>
          </div>
        )}
      </div>

      {/* Out-of-band Pending Approval Alert */}
      {pendingApprovals.length > 0 && (
        <div className="p-2.5 bg-amber-950/70 border border-amber-500/60 rounded-xl space-y-1.5">
          <div className="flex justify-between items-center text-[10px] font-bold text-amber-300">
            <span>APPROVAL REQUIRED (Tier {pendingApprovals[0].risk_tier})</span>
            <span className="font-mono text-amber-200">{pendingApprovals[0].target_summary}</span>
          </div>
          <p className="text-[10px] text-amber-100 line-clamp-2">{pendingApprovals[0].action_summary}</p>
          <button
            onClick={() => rallyApi.approveViaNativeDialog(pendingApprovals[0]).then(() => onRefresh())}
            className="w-full bg-amber-500 hover:bg-amber-400 text-slate-950 font-bold py-1 rounded text-[10px]"
          >
            Review Exact Payload & Approve
          </button>
        </div>
      )}

      {/* Quick Commands */}
      <div className="grid grid-cols-2 gap-1.5 text-[10px]">
        {[
          ["Play Arijit on YT", "Hey RALLY, open YouTube and play an Arijit Singh song"],
          ["Mail Rohan Draft", "Hey RALLY, mail Rohan that I'll be late today"],
          ["Antigravity Prompt", "Hey RALLY, open Antigravity and write a prompt to make a gaming website"],
          ["What's on screen", "Hey RALLY, what is on my screen?"],
        ].map(([label, cmd]) => (
          <button
            key={label}
            onClick={() => {
              setVoicePhraseInput(cmd);
              rallyApi.sendVoiceUtterance(cmd, true).then((r) => onRefresh(r.mission_id));
            }}
            className="bg-slate-900 hover:bg-slate-800 border border-slate-800 hover:border-cyan-500/50 p-1.5 rounded-lg text-slate-300 text-left truncate"
          >
            {label}
          </button>
        ))}
      </div>

      {/* Push-to-Talk & Barge-in Controls */}
      <div className="flex gap-1.5">
        <button
          onClick={onWakeVoice}
          className={`flex-1 py-2 rounded-xl font-bold text-xs transition ${
            isListeningLive ? "bg-cyan-500 text-slate-950" : "bg-slate-800 hover:bg-slate-700 text-cyan-300 border border-cyan-500/40"
          }`}
        >
          {isListeningLive ? "Listening..." : "Talk (F9 / Ctrl+Alt+Space)"}
        </button>
        {isSpeaking && (
          <button onClick={() => rallyApi.triggerBargeIn()} className="px-3 py-2 rounded-xl bg-violet-700 hover:bg-violet-600 text-xs font-bold text-white">
            Interrupt
          </button>
        )}
      </div>

      {voiceStatusNotice && (
        <div className="bg-cyan-950/80 border border-cyan-500/40 rounded-lg px-2.5 py-1 text-[10px] text-cyan-200 truncate">
          {voiceStatusNotice}
        </div>
      )}

      {/* Command Input Bar */}
      <form onSubmit={onSendUtterance} className="flex gap-1.5">
        <input
          value={voicePhraseInput}
          onChange={(e) => setVoicePhraseInput(e.target.value)}
          placeholder="Type English or Hinglish command..."
          className="flex-1 bg-slate-950 border border-slate-800 focus:border-cyan-500 outline-none rounded-xl px-3 py-1.5 text-xs text-white"
        />
        <button type="submit" disabled={isSubmitting} className="bg-cyan-500 hover:bg-cyan-400 disabled:bg-slate-800 px-3 py-1.5 rounded-xl text-xs font-bold text-slate-950">
          {isSubmitting ? "..." : "Run"}
        </button>
      </form>
    </div>
  );
};
