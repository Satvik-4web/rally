import { ApprovalRequest, Mission } from "./types";
export const API_BASE = "http://127.0.0.1:8765/api/v1";

let cachedApiToken = "";
let cachedApprovalSecret = "";

export function setSecurityTokens(tokens: { apiToken?: string; approvalSecret?: string }) {
  if (tokens.apiToken) cachedApiToken = tokens.apiToken;
  if (tokens.approvalSecret) cachedApprovalSecret = tokens.approvalSecret;
}

export async function initSecurityTokens(): Promise<void> {
  try {
    const sec = (window as any).rallySecurity;
    if (sec && typeof sec.getTokens === "function") {
      const tokens = await sec.getTokens();
      if (tokens?.apiToken) cachedApiToken = tokens.apiToken;
      if (tokens?.approvalSecret) cachedApprovalSecret = tokens.approvalSecret;
    }
  } catch (err) {
    console.warn("[RALLY API] Failed to initialize security credentials:", err);
  }
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  if (!cachedApiToken && (window as any).rallySecurity) {
    await initSecurityTokens();
  }
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...((options?.headers as Record<string, string>) || {}),
  };
  if (cachedApiToken && !headers["Authorization"]) {
    headers["Authorization"] = `Bearer ${cachedApiToken}`;
  }
  const res = await fetch(`${API_BASE}${path}`, { ...options, headers });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || `HTTP ${res.status}`);
  }
  return res.json();
}

export const rallyApi = {
  getHealth: () => request<any>("/health"),
  listMissions: () => request<Mission[]>("/missions"),
  createMission: (payload: any) => request<Mission>("/missions", { method: "POST", body: JSON.stringify(payload) }),
  startMission: (id: string) => request<Mission>(`/missions/${id}/start`, { method: "POST" }),
  pauseMission: (id: string) => request<Mission>(`/missions/${id}/pause`, { method: "POST" }),
  retryMission: (id: string) => request<Mission>(`/missions/${id}/retry`, { method: "POST" }),
  cancelMission: (id: string) => request<Mission>(`/missions/${id}/cancel`, { method: "POST" }),
  getMissionEvidence: (id: string) => request<any[]>(`/missions/${id}/evidence`).catch(() => []),
  getMissionEvents: (id: string) => request<any[]>(`/missions/${id}/events`).catch(() => []),

  fetchEvidenceImageBlobUrl: async (evidenceId: string): Promise<string | null> => {
    try {
      if (!cachedApiToken && (window as any).rallySecurity) await initSecurityTokens();
      const res = await fetch(`${API_BASE}/evidence/${evidenceId}/artifact`, {
        headers: cachedApiToken ? { Authorization: `Bearer ${cachedApiToken}` } : {},
      });
      if (!res.ok) return null;
      const blob = await res.blob();
      return URL.createObjectURL(blob);
    } catch {
      return null;
    }
  },

  listApprovals: () => request<ApprovalRequest[]>("/approvals"),
  approveViaNativeDialog: async (apr: ApprovalRequest) => {
    const desk = (window as any).rallyDesktop;
    if (desk && typeof desk.promptNativeApproval === "function") {
      return desk.promptNativeApproval(apr);
    }
    throw new Error("Out-of-band Electron native approval dialog is required.");
  },

  getWindows: () => request<{ windows: any[] }>("/desktop/windows"),
  emergencyStop: () => request<any>("/desktop/stop", { method: "POST" }),
  verifyLedger: () => request<any>("/ledger/verify"),
  downloadDiagnostics: async () => {
    if (!cachedApiToken && (window as any).rallySecurity) await initSecurityTokens();
    const res = await fetch(`${API_BASE}/diagnostics/export`, {
      headers: cachedApiToken ? { Authorization: `Bearer ${cachedApiToken}` } : {},
    });
    if (!res.ok) throw new Error("Failed exporting diagnostics");
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "rally-diagnostics.zip";
    a.click();
    URL.revokeObjectURL(url);
  },

  // Memory, Style Profile, Autonomy, Undo
  getMemorySnapshot: () => request<any>("/memory"),
  addContact: (payload: any) => request<any>("/memory/contacts", { method: "POST", body: JSON.stringify(payload) }),
  deleteContact: (id: string) => request<any>(`/memory/contacts/${id}`, { method: "DELETE" }),
  updateStyleProfile: (payload: any) => request<any>("/memory/style-profile", { method: "POST", body: JSON.stringify(payload) }),
  learnStyleFromSamples: (samples: string[], consent_given: boolean) =>
    request<any>("/memory/style-profile/learn", { method: "POST", body: JSON.stringify({ samples, consent_given }) }),
  setAutonomyMode: (mode: string) => request<any>("/memory/autonomy", { method: "POST", body: JSON.stringify({ mode }) }),
  deleteCorrection: (id: string) => request<any>(`/memory/corrections/${id}`, { method: "DELETE" }),
  listUndo: () => request<{ entries: any[] }>("/undo"),
  undoEntry: (entryId?: string) => request<any>(entryId ? `/undo?entry_id=${entryId}` : "/undo", { method: "POST" }),

  // Skills, Apps, Macros, MCP, Scheduler
  listSkills: () => request<{ skills: any[] }>("/skills"),
  listIndexedApps: (refresh = false) => request<{ apps: any[] }>(`/apps/index?refresh=${refresh}`),
  listMacros: () => request<{ status: any; macros: any[] }>("/macros"),
  startMacroRecording: () => request<any>("/macros/record/start", { method: "POST" }),
  stopMacroRecording: (name: string) => request<any>("/macros/record/stop", { method: "POST", body: JSON.stringify({ name }) }),
  runMacro: (id: string) => request<any>(`/macros/${id}/run`, { method: "POST" }),
  deleteMacro: (id: string) => request<any>(`/macros/${id}`, { method: "DELETE" }),
  listMcpServers: () => request<{ servers: any[] }>("/mcp/servers"),
  registerMcpServer: (name: string, command: string, args: string[]) =>
    request<any>("/mcp/servers", { method: "POST", body: JSON.stringify({ name, command, args }) }),
  listScheduledTasks: () => request<{ tasks: any[] }>("/scheduler/tasks"),
  createScheduledTask: (payload: any) => request<any>("/scheduler/tasks", { method: "POST", body: JSON.stringify(payload) }),
  deleteScheduledTask: (id: string) => request<any>(`/scheduler/tasks/${id}`, { method: "DELETE" }),

  // Voice
  getVoiceStatus: () => request<any>("/voice/status"),
  getMicrophones: () => request<{ microphones: Array<{ index: number | null; name: string }> }>("/voice/microphones"),
  startVoiceListening: () => request<any>("/voice/start", { method: "POST" }),
  wakeVoice: () => request<any>("/voice/wake", { method: "POST" }),
  pauseVoiceListening: () => request<any>("/voice/pause", { method: "POST" }),
  triggerBargeIn: () => request<any>("/voice/barge-in", { method: "POST" }),
  testMicrophone: () => request<any>("/voice/test-mic", { method: "POST" }),
  updateVoiceConfig: (payload: any) => request<any>("/voice/config", { method: "POST", body: JSON.stringify(payload) }),
  sendVoiceUtterance: (transcript: string, forceAwake = false) =>
    request<any>("/voice/utterance", { method: "POST", body: JSON.stringify({ transcript, force_awake: forceAwake }) }),
  transcribeAudio: async (audioBlob: Blob, autoExecute = true, forceAwake = false) => {
    if (!cachedApiToken && (window as any).rallySecurity) await initSecurityTokens();
    const headers: Record<string, string> = { "Content-Type": "audio/wav" };
    if (cachedApiToken) headers["Authorization"] = `Bearer ${cachedApiToken}`;
    const res = await fetch(`${API_BASE}/voice/transcribe?auto_execute=${autoExecute}&force_awake=${forceAwake}`, {
      method: "POST",
      headers,
      body: audioBlob,
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: res.statusText }));
      throw new Error(err.detail || `HTTP ${res.status}`);
    }
    return res.json();
  },
  getEventStreamUrl: () => (cachedApiToken ? `${API_BASE}/events/stream?token=${cachedApiToken}` : `${API_BASE}/events/stream`),
  initSecurityTokens,
};
