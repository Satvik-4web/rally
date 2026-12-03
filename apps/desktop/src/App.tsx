import React, { useEffect, useRef, useState } from "react";
import { rallyApi } from "./api";
import { ApprovalRequest, Contact, Mission, SavedMacro, ScheduledTask, SkillManifest, UndoEntry } from "./types";
import { AudioWaveform, encodePcm16Wav } from "./components/AudioWaveform";
import { SidecarView } from "./components/SidecarView";
import { TargetOverlay } from "./components/TargetOverlay";

type MainTab = "missions" | "memory" | "skills" | "approvals" | "settings";

export function App() {
  const params = new URLSearchParams(window.location.search);
  const isOverlay = params.get("overlay") === "1";
  const isCompanion =
    params.get("companion") === "1" ||
    params.get("sidecar") === "1" ||
    window.location.href.includes("sidecar");

  if (isOverlay) {
    return <TargetOverlay />;
  }

  const [isSidecarCollapsed, setIsSidecarCollapsed] = useState(false);
  const [activeTab, setActiveTab] = useState<MainTab>("missions");
  const [missions, setMissions] = useState<Mission[]>([]);
  const [selectedMissionId, setSelectedMissionId] = useState<string | null>(null);
  const [approvals, setApprovals] = useState<ApprovalRequest[]>([]);
  const [evidence, setEvidence] = useState<any[]>([]);
  const [evidenceUrls, setEvidenceUrls] = useState<Record<string, string>>({});
  const [missionEvents, setMissionEvents] = useState<any[]>([]);
  const [windows, setWindows] = useState<any[]>([]);
  const [healthInfo, setHealthInfo] = useState<any>(null);

  // Memory, Style, Undo, Skills, Macros, MCP, Scheduler state
  const [memorySnapshot, setMemorySnapshot] = useState<any>(null);
  const [undoEntries, setUndoEntries] = useState<UndoEntry[]>([]);
  const [skills, setSkills] = useState<SkillManifest[]>([]);
  const [macros, setMacros] = useState<SavedMacro[]>([]);
  const [macroStatus, setMacroStatus] = useState<any>(null);
  const [mcpServers, setMcpServers] = useState<any[]>([]);
  const [scheduledTasks, setScheduledTasks] = useState<ScheduledTask[]>([]);
  const [ledgerVerify, setLedgerVerify] = useState<any>(null);

  // Form Inputs
  const [voiceStatus, setVoiceStatus] = useState<any>(null);
  const [voicePhraseInput, setVoicePhraseInput] = useState("");
  const [micVolume, setMicVolume] = useState<number>(0);
  const [isListeningLive, setIsListeningLive] = useState(false);
  const [voiceStatusNotice, setVoiceStatusNotice] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [errorBanner, setErrorBanner] = useState<string | null>(null);

  // Contacts & Style Inputs
  const [newContactName, setNewContactName] = useState("");
  const [newContactEmail, setNewContactEmail] = useState("");
  const [sampleEmailsText, setSampleEmailsText] = useState("");
  const [styleConsent, setStyleConsent] = useState(false);
  const [macroNameInput, setMacroNameInput] = useState("My Routine");

  const isExecutingRef = useRef(false);
  const selectedMission = missions.find((m) => m.id === selectedMissionId) || missions[0] || null;
  const pendingApprovals = approvals.filter((a) => a.status === "pending");

  async function refreshAll(preferredMissionId?: string) {
    try {
      const [health, misList, aprList, winList, vStat] = await Promise.all([
        rallyApi.getHealth(),
        rallyApi.listMissions(),
        rallyApi.listApprovals(),
        rallyApi.getWindows(),
        rallyApi.getVoiceStatus(),
      ]);
      setHealthInfo(health);
      setMissions(misList);
      setApprovals(aprList);
      setWindows(winList.windows);
      setVoiceStatus(vStat);

      const targetId = preferredMissionId || selectedMissionId || misList[0]?.id;
      if (targetId) {
        setSelectedMissionId(targetId);
        const [evd, evts] = await Promise.all([
          rallyApi.getMissionEvidence(targetId),
          rallyApi.getMissionEvents(targetId),
        ]);
        setEvidence(evd);
        setMissionEvents(evts);
        // Load authenticated/decrypted blobs for screenshot evidence
        for (const item of evd) {
          if (item.evidence_type === "screenshot" && item.local_path && !evidenceUrls[item.id]) {
            rallyApi.fetchEvidenceImageBlobUrl(item.id).then((blobUrl) => {
              if (blobUrl) setEvidenceUrls((prev) => ({ ...prev, [item.id]: blobUrl }));
            });
          }
        }
      }
    } catch {}
  }

  async function refreshExtendedTabs() {
    try {
      const [mem, und, sk, mac, mcp, sch, led] = await Promise.all([
        rallyApi.getMemorySnapshot(),
        rallyApi.listUndo(),
        rallyApi.listSkills(),
        rallyApi.listMacros(),
        rallyApi.listMcpServers(),
        rallyApi.listScheduledTasks(),
        rallyApi.verifyLedger(),
      ]);
      setMemorySnapshot(mem);
      setUndoEntries(und.entries);
      setSkills(sk.skills);
      setMacros(mac.macros);
      setMacroStatus(mac.status);
      setMcpServers(mcp.servers);
      setScheduledTasks(sch.tasks);
      setLedgerVerify(led);
    } catch {}
  }

  useEffect(() => {
    let es: EventSource | null = null;
    let timer: any = null;
    async function init() {
      await rallyApi.initSecurityTokens();
      await refreshAll();
      await refreshExtendedTabs();
      rallyApi.startVoiceListening().catch(() => {});

      es = new EventSource(rallyApi.getEventStreamUrl());
      es.onmessage = (e) => {
        try {
          const evt = JSON.parse(e.data);
          if (evt.type === "voice.live.transcript" && evt.payload?.text) {
            setVoicePhraseInput(evt.payload.text);
            setVoiceStatusNotice(`Heard: "${evt.payload.text}"`);
            refreshAll();
          } else if (evt.type === "overlay.highlight") {
            (window as any).rallyDesktop?.showOverlay?.(evt.payload);
          } else if (evt.type === "approval.requested") {
            refreshAll();
          } else {
            refreshAll();
          }
        } catch {
          refreshAll();
        }
      };
      timer = setInterval(() => {
        refreshAll();
      }, 2500);
    }
    init();
    return () => {
      if (es) es.close();
      if (timer) clearInterval(timer);
    };
  }, [selectedMissionId]);

  // Unified AudioWorklet Pipeline (Pre-roll + Low-pass 16kHz + Adaptive VAD)
  useEffect(() => {
    let stream: MediaStream | null = null;
    let audioCtx: AudioContext | null = null;
    let workletNode: AudioWorkletNode | null = null;

    async function startWorklet() {
      try {
        if (!navigator.mediaDevices?.getUserMedia || !(window as any).AudioWorkletNode) return;
        stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
        const AudioCtx = window.AudioContext || (window as any).webkitAudioContext;
        audioCtx = new AudioCtx();
        await audioCtx.audioWorklet.addModule("/rally-audio-worklet.js");
        const src = audioCtx.createMediaStreamSource(stream);
        workletNode = new AudioWorkletNode(audioCtx, "rally-voice-worklet");

        workletNode.port.onmessage = async (event) => {
          const msg = event.data;
          if (msg.type === "level") {
            setMicVolume(msg.level);
          } else if (msg.type === "vad_start") {
            setIsListeningLive(true);
            setVoiceStatusNotice("Listening live (AudioWorklet + pre-roll)...");
            if (voiceStatus?.state === "SPEAKING") {
              rallyApi.triggerBargeIn().catch(() => {});
            }
          } else if (msg.type === "vad_end") {
            setIsListeningLive(false);
          } else if (msg.type === "utterance" && !isExecutingRef.current) {
            isExecutingRef.current = true;
            setIsListeningLive(false);
            setVoiceStatusNotice("Transcribing locally via Whisper...");
            try {
              const wavBlob = encodePcm16Wav(msg.samples, msg.sampleRate || 16000);
              const res = await rallyApi.transcribeAudio(wavBlob, true, false);
              if (res.text) {
                setVoicePhraseInput(res.text);
                setVoiceStatusNotice(`Executed: "${res.text}"`);
                setTimeout(() => setVoiceStatusNotice(null), 4000);
                await refreshAll(res.execution?.mission_id);
              } else {
                setVoiceStatusNotice(null);
              }
            } catch {
              setVoiceStatusNotice(null);
            } finally {
              isExecutingRef.current = false;
            }
          }
        };

        src.connect(workletNode);
        // Connect silently to keep audio graph active without speaker feedback
        const silentGain = audioCtx.createGain();
        silentGain.gain.value = 0;
        workletNode.connect(silentGain);
        silentGain.connect(audioCtx.destination);
      } catch {}
    }
    startWorklet();

    return () => {
      if (workletNode) workletNode.disconnect();
      if (stream) stream.getTracks().forEach((t) => t.stop());
      if (audioCtx) audioCtx.close().catch(() => {});
    };
  }, []);

  async function handleWakeVoice() {
    setIsListeningLive(true);
    setVoiceStatusNotice("Live voice window activated...");
    try {
      await rallyApi.wakeVoice();
      await refreshAll();
    } catch {}
  }

  async function handleSendUtterance(e: React.FormEvent) {
    e.preventDefault();
    if (!voicePhraseInput.trim() || isSubmitting) return;
    setIsSubmitting(true);
    setErrorBanner(null);
    try {
      const res = await rallyApi.sendVoiceUtterance(voicePhraseInput.trim(), true);
      if (res.mission_id) setSelectedMissionId(res.mission_id);
      await refreshAll(res.mission_id);
      await refreshExtendedTabs();
    } catch (err: any) {
      setErrorBanner(err?.message || "Command failed");
    } finally {
      setIsSubmitting(false);
    }
  }

  if (isCompanion) {
    return (
      <SidecarView
        collapsed={isSidecarCollapsed}
        onToggleCollapse={setIsSidecarCollapsed}
        voiceStatus={voiceStatus}
        micVolume={micVolume}
        isListeningLive={isListeningLive}
        voicePhraseInput={voicePhraseInput}
        setVoicePhraseInput={setVoicePhraseInput}
        voiceStatusNotice={voiceStatusNotice}
        isSubmitting={isSubmitting}
        pendingApprovals={pendingApprovals}
        onSendUtterance={handleSendUtterance}
        onWakeVoice={handleWakeVoice}
        onRefresh={refreshAll}
      />
    );
  }

  return (
    <div className="min-h-screen bg-[#090b10] text-slate-100 flex flex-col">
      {/* Top Bar */}
      <header className="border-b border-slate-800/90 bg-[#0d111a] px-6 py-3 flex items-center justify-between">
        <div className="flex items-center gap-3">
          <div className="h-8 w-8 rounded-lg bg-cyan-500/15 border border-cyan-500/40 flex items-center justify-center font-black text-cyan-300 text-xs">R3</div>
          <div>
            <h1 className="text-sm font-bold tracking-tight">RALLY <span className="text-cyan-400 font-mono">3.0</span></h1>
            <p className="text-[11px] text-slate-400">Universal Local-First Windows Voice Agent</p>
          </div>
          <span className="ml-3 text-[11px] font-mono px-2.5 py-1 rounded-md bg-slate-900 border border-slate-800 text-cyan-300">
            {voiceStatus?.state || "IDLE"}
          </span>
          <span className="text-[11px] font-mono px-2.5 py-1 rounded-md bg-emerald-950/60 border border-emerald-700/50 text-emerald-300">
            Autonomy: {(memorySnapshot?.autonomy_mode || "balanced").toUpperCase()}
          </span>
        </div>

        <div className="flex items-center gap-2">
          <button onClick={handleWakeVoice} className="text-xs px-3 py-1.5 rounded-lg bg-cyan-500 hover:bg-cyan-400 text-slate-950 font-bold">
            Talk Now (Ctrl+Alt+Space)
          </button>
          <button onClick={() => rallyApi.downloadDiagnostics()} className="text-xs px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 border border-slate-700">
            Export Diagnostics
          </button>
          <button onClick={() => rallyApi.emergencyStop().then(() => refreshAll())} className="bg-red-600 hover:bg-red-500 text-white font-bold text-xs px-3.5 py-1.5 rounded-lg">
            STOP (Ctrl+Alt+Backspace)
          </button>
        </div>
      </header>

      {errorBanner && (
        <div className="bg-red-950/80 border-b border-red-800 px-6 py-2 text-xs text-red-200 flex justify-between">
          <span>{errorBanner}</span>
          <button onClick={() => setErrorBanner(null)} className="underline">Dismiss</button>
        </div>
      )}

      {/* Navigation */}
      <nav className="border-b border-slate-800/80 bg-[#0b0e16] px-6 flex gap-6 text-xs font-medium">
        {(
          [
            ["missions", `Mission Control (${missions.length})`],
            ["memory", "Memory, Style & Undo"],
            ["skills", `Skills (${skills.length}), Macros & Triggers`],
            ["approvals", `Approvals (${pendingApprovals.length}) & Audit Ledger`],
            ["settings", "Settings, Privacy & Workspace"],
          ] as const
        ).map(([k, label]) => (
          <button
            key={k}
            onClick={() => {
              setActiveTab(k);
              refreshExtendedTabs();
            }}
            className={`py-3 border-b-2 transition ${activeTab === k ? "border-cyan-400 text-cyan-300 font-semibold" : "border-transparent text-slate-400 hover:text-slate-200"}`}
          >
            {label}
          </button>
        ))}
      </nav>

      {/* Main Content */}
      <main className="flex-1 p-6 grid grid-cols-12 gap-6">
        {/* Left Sidebar: Command Bar & Ledger */}
        <section className="col-span-4 space-y-4">
          <form onSubmit={handleSendUtterance} className="bg-[#111520] border border-slate-800 rounded-xl p-4 space-y-3">
            <div className="flex justify-between items-center">
              <span className="text-xs font-semibold uppercase tracking-wider text-cyan-400">Universal Command Bar</span>
              <span className="text-[10px] font-mono text-slate-400">English / Hinglish</span>
            </div>
            <AudioWaveform level={micVolume} active={isListeningLive} speaking={voiceStatus?.state === "SPEAKING"} />
            <textarea
              rows={2}
              value={voicePhraseInput}
              onChange={(e) => setVoicePhraseInput(e.target.value)}
              placeholder='Try: "Open YouTube and play an Arijit Singh song", "Mail Rohan that I will be late", "Set volume to 30"'
              className="w-full bg-slate-950 border border-slate-800 focus:border-cyan-500 rounded-lg p-2.5 text-sm text-white outline-none"
            />
            {voiceStatusNotice && <div className="text-[11px] text-cyan-300 font-mono">{voiceStatusNotice}</div>}
            <button type="submit" disabled={isSubmitting} className="w-full bg-cyan-500 hover:bg-cyan-400 disabled:bg-slate-800 py-2 rounded-lg text-xs font-bold text-slate-950">
              {isSubmitting ? "Executing Loop..." : "Execute Goal"}
            </button>
          </form>

          <div className="bg-[#111520] border border-slate-800 rounded-xl p-4 space-y-2 max-h-[520px] overflow-y-auto">
            <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-400">Mission Ledger</h2>
            {missions.map((m) => (
              <div
                key={m.id}
                onClick={() => {
                  setSelectedMissionId(m.id);
                  setActiveTab("missions");
                }}
                className={`p-3 rounded-lg border cursor-pointer transition ${
                  selectedMission?.id === m.id ? "border-cyan-500/70 bg-cyan-950/20" : "border-slate-800 bg-slate-950 hover:border-slate-700"
                }`}
              >
                <div className="flex justify-between items-center gap-2">
                  <span className="text-xs font-semibold truncate text-slate-100">{m.title}</span>
                  <span className="text-[10px] font-mono px-2 py-0.5 rounded bg-slate-900 text-cyan-300 border border-slate-800">{m.status}</span>
                </div>
                <p className="text-[11px] text-slate-400 mt-1 truncate">{m.objective}</p>
              </div>
            ))}
          </div>
        </section>

        {/* Right Panel */}
        <section className="col-span-8 space-y-4">
          {activeTab === "missions" && selectedMission && (
            <div className="bg-[#111520] border border-slate-800 rounded-xl p-5 space-y-5">
              <div className="flex justify-between items-center border-b border-slate-800 pb-3">
                <div>
                  <h2 className="text-base font-bold text-slate-100">{selectedMission.title}</h2>
                  <p className="text-xs text-slate-400">{selectedMission.objective}</p>
                </div>
                <div className="flex gap-2">
                  <button onClick={() => rallyApi.startMission(selectedMission.id).then(() => refreshAll())} className="bg-emerald-600 hover:bg-emerald-500 px-3 py-1.5 rounded-lg text-xs font-bold text-white">Run / Resume</button>
                  <button onClick={() => rallyApi.retryMission(selectedMission.id).then(() => refreshAll())} className="bg-cyan-600 hover:bg-cyan-500 px-3 py-1.5 rounded-lg text-xs font-bold text-white">Retry</button>
                  <button onClick={() => rallyApi.pauseMission(selectedMission.id).then(() => refreshAll())} className="bg-amber-600 hover:bg-amber-500 px-3 py-1.5 rounded-lg text-xs font-bold text-white">Pause</button>
                  <button onClick={() => rallyApi.cancelMission(selectedMission.id).then(() => refreshAll())} className="bg-slate-800 hover:bg-slate-700 px-3 py-1.5 rounded-lg text-xs font-semibold">Cancel</button>
                </div>
              </div>

              <div className="space-y-2">
                <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">Plan & Verification Steps</h3>
                {selectedMission.steps.map((s) => (
                  <div key={s.id} className="p-3 rounded-lg bg-slate-950 border border-slate-800 flex justify-between items-center text-xs">
                    <div>
                      <span className="font-semibold text-slate-100">#{s.step_order + 1} {s.title}</span>
                      <span className="ml-2 text-[10px] font-mono text-slate-400">[{s.action_type} • Tier {s.risk_tier}]</span>
                      <p className="text-slate-400 mt-0.5">{s.description}</p>
                    </div>
                    <span className="font-mono px-2.5 py-1 rounded bg-slate-900 border border-slate-800 text-cyan-300">{s.status}</span>
                  </div>
                ))}
              </div>

              <div className="grid grid-cols-2 gap-4">
                <div className="space-y-2">
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">Verified Evidence ({evidence.length})</h3>
                  <div className="space-y-2 max-h-72 overflow-y-auto">
                    {evidence.map((ev) => (
                      <div key={ev.id} className="p-3 rounded-lg bg-slate-950 border border-slate-800 text-xs space-y-2">
                        <div className="flex justify-between font-mono text-[10px]">
                          <span className="text-emerald-400 font-bold">{ev.evidence_type}</span>
                          <span className="text-slate-500">{ev.metadata?.encrypted ? "ENCRYPTED AT REST" : ""}</span>
                        </div>
                        {evidenceUrls[ev.id] && <img src={evidenceUrls[ev.id]} alt="Evidence" className="rounded border border-slate-800 max-h-40 object-cover" />}
                        <pre className="text-[10px] text-slate-300 overflow-x-auto">{JSON.stringify(ev.metadata, null, 2)}</pre>
                      </div>
                    ))}
                  </div>
                </div>

                <div className="space-y-2">
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">Live Execution Events ({missionEvents.length})</h3>
                  <div className="bg-slate-950 border border-slate-800 rounded-lg p-3 max-h-72 overflow-y-auto space-y-1 font-mono text-[11px]">
                    {missionEvents.map((e) => (
                      <div key={e.event_id} className="text-slate-300">
                        <span className="text-slate-500">[{new Date(e.timestamp).toLocaleTimeString()}]</span>{" "}
                        <span className="text-cyan-400">{e.type}</span>: {e.payload?.message || e.payload?.reason || JSON.stringify(e.payload)}
                      </div>
                    ))}
                  </div>
                </div>
              </div>
            </div>
          )}

          {activeTab === "memory" && (
            <div className="space-y-4">
              {/* Contacts */}
              <div className="bg-[#111520] border border-slate-800 rounded-xl p-5 space-y-3">
                <h2 className="text-sm font-bold">Contacts Book ({memorySnapshot?.contacts?.length || 0})</h2>
                <div className="flex gap-2">
                  <input value={newContactName} onChange={(e) => setNewContactName(e.target.value)} placeholder="Name" className="bg-slate-950 border border-slate-800 rounded-lg px-3 py-1.5 text-xs flex-1" />
                  <input value={newContactEmail} onChange={(e) => setNewContactEmail(e.target.value)} placeholder="Email" className="bg-slate-950 border border-slate-800 rounded-lg px-3 py-1.5 text-xs flex-1" />
                  <button
                    onClick={() =>
                      rallyApi.addContact({ name: newContactName, email: newContactEmail }).then(() => {
                        setNewContactName("");
                        setNewContactEmail("");
                        refreshExtendedTabs();
                      })
                    }
                    className="bg-cyan-500 text-slate-950 font-bold px-3 py-1.5 rounded-lg text-xs"
                  >
                    Add Contact
                  </button>
                </div>
                <div className="grid grid-cols-2 gap-2">
                  {(memorySnapshot?.contacts || []).map((c: Contact) => (
                    <div key={c.id} className="p-2.5 rounded-lg bg-slate-950 border border-slate-800 flex justify-between items-center text-xs">
                      <div>
                        <div className="font-semibold text-slate-100">{c.name}</div>
                        <div className="text-slate-400 text-[11px]">{c.email || c.phone}</div>
                      </div>
                      <button onClick={() => rallyApi.deleteContact(c.id).then(refreshExtendedTabs)} className="text-red-400 hover:underline text-[11px]">Delete</button>
                    </div>
                  ))}
                </div>
              </div>

              {/* Writing Style Learning */}
              <div className="bg-[#111520] border border-slate-800 rounded-xl p-5 space-y-3">
                <h2 className="text-sm font-bold">Personal Style Profile</h2>
                <pre className="bg-slate-950 border border-slate-800 p-3 rounded-lg text-xs text-cyan-300">{JSON.stringify(memorySnapshot?.style_profile, null, 2)}</pre>
                <textarea
                  rows={2}
                  value={sampleEmailsText}
                  onChange={(e) => setSampleEmailsText(e.target.value)}
                  placeholder="Paste 1-3 sample sent emails here to let RALLY learn your greeting, formality, and sign-off locally..."
                  className="w-full bg-slate-950 border border-slate-800 rounded-lg p-2.5 text-xs"
                />
                <div className="flex items-center justify-between">
                  <label className="flex items-center gap-2 text-xs text-slate-300">
                    <input type="checkbox" checked={styleConsent} onChange={(e) => setStyleConsent(e.target.checked)} />
                    <span>I consent to RALLY analyzing these sample emails strictly locally on this laptop</span>
                  </label>
                  <button
                    disabled={!styleConsent || !sampleEmailsText.trim()}
                    onClick={() => rallyApi.learnStyleFromSamples(sampleEmailsText.split("\n---\n"), styleConsent).then(() => { setSampleEmailsText(""); refreshExtendedTabs(); })}
                    className="bg-emerald-600 disabled:bg-slate-800 px-3 py-1.5 rounded-lg text-xs font-bold text-white"
                  >
                    Learn My Style
                  </button>
                </div>
              </div>

              {/* Undo Journal */}
              <div className="bg-[#111520] border border-slate-800 rounded-xl p-5 space-y-3">
                <div className="flex justify-between items-center">
                  <h2 className="text-sm font-bold">File Undo Journal ({undoEntries.length})</h2>
                  <button onClick={() => rallyApi.undoEntry().then(refreshExtendedTabs)} className="bg-amber-600 hover:bg-amber-500 px-3 py-1 rounded-lg text-xs font-bold text-white">Undo Latest</button>
                </div>
                {undoEntries.map((u) => (
                  <div key={u.id} className="p-2.5 rounded-lg bg-slate-950 border border-slate-800 flex justify-between items-center text-xs">
                    <div>
                      <span className="font-mono text-cyan-400">[{u.operation_type}]</span> {u.description}
                    </div>
                    {u.undone ? (
                      <span className="text-slate-500 font-mono text-[10px]">UNDONE</span>
                    ) : (
                      <button onClick={() => rallyApi.undoEntry(u.id).then(refreshExtendedTabs)} className="text-amber-300 hover:underline font-semibold">Undo</button>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}

          {activeTab === "skills" && (
            <div className="space-y-4">
              {/* Skills Registry */}
              <div className="bg-[#111520] border border-slate-800 rounded-xl p-5 space-y-3">
                <h2 className="text-sm font-bold">Loaded Plugin Skills ({skills.length})</h2>
                <div className="grid grid-cols-2 gap-3">
                  {skills.map((s) => (
                    <div key={s.id} className="p-3 rounded-lg bg-slate-950 border border-slate-800 text-xs space-y-1">
                      <div className="flex justify-between">
                        <span className="font-bold text-cyan-300">{s.name}</span>
                        <span className="font-mono text-[10px] text-slate-400">Tier {s.risk_tier}</span>
                      </div>
                      <p className="text-slate-400">{s.description}</p>
                    </div>
                  ))}
                </div>
              </div>

              {/* Teach-by-Demonstration Macros */}
              <div className="bg-[#111520] border border-slate-800 rounded-xl p-5 space-y-3">
                <div className="flex justify-between items-center">
                  <h2 className="text-sm font-bold">Teach-by-Demonstration Macros ({macros.length})</h2>
                  <div className="flex gap-2">
                    <input value={macroNameInput} onChange={(e) => setMacroNameInput(e.target.value)} className="bg-slate-950 border border-slate-800 rounded px-2 py-1 text-xs" />
                    {macroStatus?.recording ? (
                      <button onClick={() => rallyApi.stopMacroRecording(macroNameInput).then(refreshExtendedTabs)} className="bg-red-600 px-3 py-1 rounded text-xs font-bold">Stop & Save Macro</button>
                    ) : (
                      <button onClick={() => rallyApi.startMacroRecording().then(refreshExtendedTabs)} className="bg-cyan-500 text-slate-950 px-3 py-1 rounded text-xs font-bold">Watch Me Do This</button>
                    )}
                  </div>
                </div>
                {macros.map((m) => (
                  <div key={m.id} className="p-2.5 rounded-lg bg-slate-950 border border-slate-800 flex justify-between items-center text-xs">
                    <div>
                      <span className="font-semibold">{m.name}</span> <span className="text-slate-400">({m.steps.length} steps • ran {m.run_count}x)</span>
                    </div>
                    <button onClick={() => rallyApi.runMacro(m.id).then(refreshExtendedTabs)} className="bg-emerald-600 px-2.5 py-1 rounded text-[11px] font-bold">Replay</button>
                  </div>
                ))}
              </div>

              {/* MCP & Scheduled Triggers */}
              <div className="bg-[#111520] border border-slate-800 rounded-xl p-5 space-y-3">
                <h2 className="text-sm font-bold">Scheduled & Download Automations ({scheduledTasks.length}) • MCP Servers ({mcpServers.length})</h2>
                {scheduledTasks.map((t) => (
                  <div key={t.id} className="p-2.5 rounded-lg bg-slate-950 border border-slate-800 flex justify-between items-center text-xs">
                    <span><strong className="text-cyan-300">[{t.trigger_type}]</strong> {t.name} → {t.command_text}</span>
                    <button onClick={() => rallyApi.deleteScheduledTask(t.id).then(refreshExtendedTabs)} className="text-red-400 text-[11px]">Remove</button>
                  </div>
                ))}
              </div>
            </div>
          )}

          {activeTab === "approvals" && (
            <div className="space-y-4">
              <div className="bg-[#111520] border border-slate-800 rounded-xl p-5 space-y-3">
                <h2 className="text-sm font-bold">Out-of-Band Consequential Approval Queue</h2>
                {approvals.map((apr) => (
                  <div key={apr.id} className="p-3.5 rounded-lg bg-slate-950 border border-slate-800 space-y-2 text-xs">
                    <div className="flex justify-between items-center">
                      <span className="font-bold text-amber-300">{apr.action_summary}</span>
                      <span className="font-mono text-[11px] text-slate-400">{apr.status.toUpperCase()}</span>
                    </div>
                    <div>Target: <span className="text-cyan-300">{apr.target_summary}</span></div>
                    {apr.action_payload && (
                      <pre className="bg-slate-900 p-2 rounded text-[11px] text-slate-200 overflow-x-auto">{JSON.stringify(apr.action_payload, null, 2)}</pre>
                    )}
                    {apr.status === "pending" && (
                      <button onClick={() => rallyApi.approveViaNativeDialog(apr).then(() => refreshAll())} className="bg-amber-500 hover:bg-amber-400 text-slate-950 px-3 py-1.5 rounded-lg font-bold">
                        Open Native OS Confirmation Dialog
                      </button>
                    )}
                  </div>
                ))}
              </div>

              <div className="bg-[#111520] border border-slate-800 rounded-xl p-5 space-y-2">
                <div className="flex justify-between items-center">
                  <h2 className="text-sm font-bold">SHA-256 Hash-Chained Audit Ledger</h2>
                  <button onClick={() => rallyApi.verifyLedger().then(setLedgerVerify)} className="bg-slate-800 px-3 py-1 rounded text-xs">Re-Verify Chain</button>
                </div>
                <pre className="bg-slate-950 border border-slate-800 rounded-lg p-3 text-xs text-emerald-300">{JSON.stringify(ledgerVerify, null, 2)}</pre>
              </div>
            </div>
          )}

          {activeTab === "settings" && (
            <div className="space-y-4">
              <div className="bg-[#111520] border border-slate-800 rounded-xl p-5 space-y-4 text-xs">
                <h2 className="text-sm font-bold">Autonomy Dial & Safety Policy</h2>
                <div className="grid grid-cols-3 gap-3">
                  {[
                    ["ask_first", "Ask-First", "Confirms every desktop action beyond read-only observation."],
                    ["balanced", "Balanced (Default)", "Runs safe local actions automatically; pauses on external sends, deletes, or purchases."],
                    ["autopilot", "Autopilot", "Full execution speed while STILL enforcing immutable ALWAYS-CONFIRM rules."],
                  ].map(([id, title, desc]) => (
                    <button
                      key={id}
                      onClick={() => rallyApi.setAutonomyMode(id).then(refreshExtendedTabs)}
                      className={`p-3 rounded-lg border text-left ${
                        memorySnapshot?.autonomy_mode === id ? "border-cyan-400 bg-cyan-950/30" : "border-slate-800 bg-slate-950"
                      }`}
                    >
                      <div className="font-bold text-slate-100">{title}</div>
                      <p className="text-slate-400 mt-1">{desc}</p>
                    </button>
                  ))}
                </div>

                <h3 className="text-xs font-bold uppercase text-slate-400 pt-2">Privacy & Models (Zero-Cost Local by Default)</h3>
                <div className="grid grid-cols-2 gap-3">
                  <label className="flex items-center justify-between p-3 rounded-lg bg-slate-950 border border-slate-800">
                    <span>Start RALLY when Windows starts (Startup Shortcut)</span>
                    <input
                      type="checkbox"
                      checked={Boolean(voiceStatus?.windows_startup_enabled)}
                      onChange={(e) => rallyApi.updateVoiceConfig({ windows_startup: e.target.checked }).then(() => refreshAll())}
                    />
                  </label>
                  <label className="flex items-center justify-between p-3 rounded-lg bg-slate-950 border border-amber-900/60">
                    <span className="text-amber-300">Allow Optional Cloud Models (OFF — Leaves Machine)</span>
                    <input
                      type="checkbox"
                      checked={Boolean(healthInfo?.allow_cloud_models)}
                      onChange={(e) => rallyApi.updateVoiceConfig({ allow_cloud_models: e.target.checked }).then(() => refreshAll())}
                    />
                  </label>
                </div>

                <h3 className="text-xs font-bold uppercase text-slate-400 pt-2">Observed Windows ({windows.length})</h3>
                <div className="bg-slate-950 border border-slate-800 rounded-lg p-3 max-h-48 overflow-y-auto space-y-1">
                  {windows.map((w) => (
                    <div key={w.window_id} className="flex justify-between py-1 border-b border-slate-900">
                      <span>{w.title} ({w.process_name})</span>
                      <span className="font-mono text-slate-500">{w.is_sensitive ? "SENSITIVE (SKIPPED)" : `HWND ${w.window_id}`}</span>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          )}
        </section>
      </main>
    </div>
  );
}
