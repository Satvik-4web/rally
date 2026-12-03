import { app, BrowserWindow, globalShortcut, screen, ipcMain, dialog } from "electron";
import path from "path";
import fs from "fs";
import http from "http";
import { spawn, ChildProcess } from "child_process";

const logFile = path.join(__dirname, "../electron_runtime.log");
function log(msg: string) {
  try {
    fs.appendFileSync(logFile, `[${new Date().toISOString()}] ${msg}\n`);
  } catch {}
}

log("=== RALLY 3.0 Electron Main Process Booting ===");

const gotTheLock = app.requestSingleInstanceLock();
if (!gotTheLock) {
  app.quit();
} else {
  app.on("second-instance", () => {
    if (sidecarWindow && !sidecarWindow.isDestroyed()) {
      if (sidecarWindow.isMinimized()) sidecarWindow.restore();
      sidecarWindow.show();
      sidecarWindow.focus();
    }
  });
}

let mainWindow: BrowserWindow | null = null;
let sidecarWindow: BrowserWindow | null = null;
let overlayWindow: BrowserWindow | null = null;
let backendProcess: ChildProcess | null = null;
let isSidecarCollapsed = false;

const DEV_URL = process.env.RALLY_DESKTOP_DEV_URL || "http://127.0.0.1:5173";
const API_BASE = "http://127.0.0.1:8765/api/v1";

function getDistPath(): string {
  return path.join(__dirname, "../dist/index.html");
}

function isUrlReachable(urlStr: string): Promise<boolean> {
  return new Promise((resolve) => {
    try {
      const req = http.get(urlStr, { timeout: 600 }, (res) => {
        res.resume();
        resolve(res.statusCode ? res.statusCode < 500 : false);
      });
      req.on("error", () => resolve(false));
      req.on("timeout", () => {
        req.destroy();
        resolve(false);
      });
    } catch {
      resolve(false);
    }
  });
}

function getOrchestratorPaths(): { pyExe: string; cwd: string } | null {
  const candidates = [
    path.resolve(__dirname, "../../../services/orchestrator"),
    path.resolve(__dirname, "../../services/orchestrator"),
    path.resolve(process.cwd(), "services/orchestrator"),
  ];
  for (const dir of candidates) {
    const py = path.join(dir, ".venv/Scripts/python.exe");
    if (fs.existsSync(py)) return { pyExe: py, cwd: dir };
  }
  return null;
}

function getSecurityCredentials(): { apiToken: string; approvalSecret: string } {
  const orchestrator = getOrchestratorPaths();
  if (orchestrator) {
    const tokenPath = path.join(orchestrator.cwd, "data/.rally_token");
    const secretPath = path.join(orchestrator.cwd, "data/.rally_approval_secret");
    const apiToken = fs.existsSync(tokenPath) ? fs.readFileSync(tokenPath, "utf-8").trim() : "";
    const approvalSecret = fs.existsSync(secretPath) ? fs.readFileSync(secretPath, "utf-8").trim() : "";
    return { apiToken, approvalSecret };
  }
  return { apiToken: "", approvalSecret: "" };
}

function postApi(endpoint: string, bodyObj?: any, includeApprovalSecret = false): Promise<{ statusCode: number; body: string }> {
  const { apiToken, approvalSecret } = getSecurityCredentials();
  return new Promise((resolve) => {
    try {
      const payload = bodyObj ? JSON.stringify(bodyObj) : "";
      const headers: Record<string, string> = {
        Host: "127.0.0.1:8765",
        "Content-Type": "application/json",
      };
      if (apiToken) headers["Authorization"] = `Bearer ${apiToken}`;
      if (includeApprovalSecret && approvalSecret) headers["X-Rally-Approval-Token"] = approvalSecret;
      if (payload) headers["Content-Length"] = String(Buffer.byteLength(payload));

      const req = http.request(`http://127.0.0.1:8765/api/v1${endpoint}`, { method: "POST", headers }, (res) => {
        let data = "";
        res.on("data", (c) => (data += c));
        res.on("end", () => resolve({ statusCode: res.statusCode || 0, body: data }));
      });
      req.on("error", () => resolve({ statusCode: 0, body: "" }));
      if (payload) req.write(payload);
      req.end();
    } catch {
      resolve({ statusCode: 0, body: "" });
    }
  });
}

async function ensureBackendRunning() {
  if (!(await isUrlReachable(`${API_BASE}/health`))) {
    const target = getOrchestratorPaths();
    if (target) {
      backendProcess = spawn(target.pyExe, ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8765"], {
        cwd: target.cwd,
        stdio: "ignore",
        windowsHide: true,
      });
      for (let i = 0; i < 20; i++) {
        await new Promise((r) => setTimeout(r, 250));
        if (await isUrlReachable(`${API_BASE}/health`)) break;
      }
    }
  }
}

async function loadAppWindow(win: BrowserWindow, searchParams = "") {
  const isViteUp = await isUrlReachable(DEV_URL);
  if (isViteUp) {
    win.loadURL(`${DEV_URL}${searchParams ? `?${searchParams}` : ""}`);
  } else {
    const distIndex = getDistPath();
    if (fs.existsSync(distIndex)) {
      win.loadFile(distIndex, searchParams ? { search: searchParams } : {});
    } else {
      win.loadURL(`${DEV_URL}${searchParams ? `?${searchParams}` : ""}`);
    }
  }
}

function createMainWindow(): BrowserWindow {
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.show();
    mainWindow.focus();
    return mainWindow;
  }
  mainWindow = new BrowserWindow({
    width: 1380,
    height: 900,
    backgroundColor: "#090b10",
    title: "RALLY 3.0 — Mission Control & Personal Assistant",
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });
  loadAppWindow(mainWindow);
  return mainWindow;
}

function getExpandedBounds() {
  const { width, height } = screen.getPrimaryDisplay().workAreaSize;
  const targetHeight = Math.min(720, height - 28);
  const targetWidth = 390;
  return {
    x: width - targetWidth - 12,
    y: Math.max(14, Math.round((height - targetHeight) / 2)),
    width: targetWidth,
    height: targetHeight,
  };
}

function getCollapsedBounds() {
  const { width, height } = screen.getPrimaryDisplay().workAreaSize;
  return { x: width - 74, y: Math.round(height / 2) - 45, width: 66, height: 90 };
}

function ensureSidecarWindow(): BrowserWindow {
  if (!sidecarWindow || sidecarWindow.isDestroyed()) {
    const bounds = getExpandedBounds();
    sidecarWindow = new BrowserWindow({
      ...bounds,
      alwaysOnTop: true,
      frame: false,
      transparent: false,
      resizable: true,
      hasShadow: true,
      backgroundColor: "#090b10",
      title: "RALLY 3.0 Sidecar",
      webPreferences: {
        preload: path.join(__dirname, "preload.js"),
        contextIsolation: true,
        nodeIntegration: false,
      },
    });
    sidecarWindow.setAlwaysOnTop(true, "floating");
    sidecarWindow.setVisibleOnAllWorkspaces(true);
    loadAppWindow(sidecarWindow, "sidecar=1&companion=1");
  }
  return sidecarWindow;
}

function showHighlightOverlay(box: { x: number; y: number; width: number; height: number; label: string }) {
  if (!overlayWindow || overlayWindow.isDestroyed()) {
    const { width, height } = screen.getPrimaryDisplay().bounds;
    overlayWindow = new BrowserWindow({
      x: 0,
      y: 0,
      width,
      height,
      frame: false,
      transparent: true,
      alwaysOnTop: true,
      skipTaskbar: true,
      focusable: false,
      webPreferences: {
        preload: path.join(__dirname, "preload.js"),
        contextIsolation: true,
        nodeIntegration: false,
      },
    });
    overlayWindow.setIgnoreMouseEvents(true);
    loadAppWindow(overlayWindow, "overlay=1");
  }
  overlayWindow.showInactive();
  overlayWindow.webContents.send("overlay:target", box);
  setTimeout(() => {
    if (overlayWindow && !overlayWindow.isDestroyed()) overlayWindow.hide();
  }, 2200);
}

function toggleSidecarWindow() {
  const win = ensureSidecarWindow();
  if (win.isVisible()) win.hide();
  else {
    win.show();
    win.focus();
  }
}

async function activateLiveVoice() {
  const win = ensureSidecarWindow();
  if (isSidecarCollapsed) expandSidecar();
  if (win.isMinimized()) win.restore();
  win.show();
  win.focus();
  win.webContents.send("voice:wake");
  await postApi("/voice/wake");
}

function collapseSidecar() {
  if (sidecarWindow && !sidecarWindow.isDestroyed()) {
    sidecarWindow.setBounds(getCollapsedBounds());
    isSidecarCollapsed = true;
    sidecarWindow.webContents.send("sidecar:state", { collapsed: true });
  }
}

function expandSidecar() {
  if (sidecarWindow && !sidecarWindow.isDestroyed()) {
    sidecarWindow.setBounds(getExpandedBounds());
    isSidecarCollapsed = false;
    sidecarWindow.webContents.send("sidecar:state", { collapsed: false });
  }
}

// --- Out-of-Band Native OS Approval Dialog ---
ipcMain.handle("approval:native-prompt", async (_evt, req: any) => {
  const payload = req.action_payload || {};
  const details = [
    `Action: ${req.action_summary}`,
    `Target: ${req.target_summary}`,
    payload.recipient ? `Recipient: ${payload.recipient}` : "",
    payload.subject ? `Subject: ${payload.subject}` : "",
    payload.body ? `\nMessage Body:\n${payload.body}` : "",
    payload.source_path ? `File Path: ${payload.source_path}` : "",
  ]
    .filter(Boolean)
    .join("\n");

  const result = await dialog.showMessageBox({
    type: "warning",
    buttons: ["Approve & Execute", "Reject"],
    defaultId: 1,
    cancelId: 1,
    title: `RALLY Security Gate — Tier ${req.risk_tier} Confirmation`,
    message: "Confirm consequential action before RALLY executes it:",
    detail: details,
  });

  if (result.response === 0) {
    const res = await postApi(`/approvals/${req.id}/approve`, { resolved_by: "native_os_dialog" }, true);
    return { approved: true, result: res };
  } else {
    const res = await postApi(`/approvals/${req.id}/reject`, { resolved_by: "native_os_dialog" }, true);
    return { approved: false, result: res };
  }
});

// IPC Handlers
ipcMain.handle("security:get-tokens", () => {
  const { apiToken } = getSecurityCredentials();
  // Renderer holds API bearer token; APPROVAL_SECRET remains out-of-band in Electron Main for native OS dialog
  return { apiToken, approvalSecret: "" };
});
ipcMain.on("sidecar:collapse", () => collapseSidecar());
ipcMain.on("sidecar:expand", () => expandSidecar());
ipcMain.on("sidecar:toggle", () => (isSidecarCollapsed ? expandSidecar() : collapseSidecar()));
ipcMain.on("dashboard:open", () => createMainWindow());
ipcMain.on("voice:wake", () => activateLiveVoice());
ipcMain.on("overlay:show", (_e, box) => showHighlightOverlay(box));

app.whenReady().then(() => {
  const sidecar = ensureSidecarWindow();
  sidecar.show();
  createMainWindow();

  // Non-colliding Global Shortcuts
  const hotkeys = [
    { key: "CommandOrControl+Alt+Space", fn: activateLiveVoice },
    { key: "F9", fn: activateLiveVoice },
    { key: "CommandOrControl+Alt+R", fn: toggleSidecarWindow },
    { key: "CommandOrControl+Alt+Backspace", fn: () => postApi("/desktop/stop") },
  ];
  for (const h of hotkeys) {
    try {
      const ok = globalShortcut.register(h.key, h.fn);
      log(`Hotkey [${h.key}]: ${ok ? "ACTIVE" : "OCCUPIED"}`);
    } catch {}
  }

  ensureBackendRunning().then(() => {
    postApi("/voice/start");
  });
});

app.on("will-quit", () => {
  globalShortcut.unregisterAll();
  if (backendProcess) {
    try {
      backendProcess.kill();
    } catch {}
  }
});
