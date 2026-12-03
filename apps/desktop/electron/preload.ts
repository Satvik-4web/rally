import { contextBridge, ipcRenderer } from "electron";

contextBridge.exposeInMainWorld("rallyDesktop", {
  version: "3.0.0",
  collapseSidecar: () => ipcRenderer.send("sidecar:collapse"),
  expandSidecar: () => ipcRenderer.send("sidecar:expand"),
  toggleSidecar: () => ipcRenderer.send("sidecar:toggle"),
  openDashboard: () => ipcRenderer.send("dashboard:open"),
  wakeVoice: () => ipcRenderer.send("voice:wake"),
  showOverlay: (box: { x: number; y: number; width: number; height: number; label: string }) =>
    ipcRenderer.send("overlay:show", box),
  promptNativeApproval: (approvalRequest: any) => ipcRenderer.invoke("approval:native-prompt", approvalRequest),
  onWake: (callback: () => void) => {
    const handler = () => callback();
    ipcRenderer.on("voice:wake", handler);
    return () => ipcRenderer.removeListener("voice:wake", handler);
  },
  onOverlayTarget: (callback: (box: any) => void) => {
    const handler = (_evt: any, box: any) => callback(box);
    ipcRenderer.on("overlay:target", handler);
    return () => ipcRenderer.removeListener("overlay:target", handler);
  },
});

contextBridge.exposeInMainWorld("rallySecurity", {
  getTokens: () => ipcRenderer.invoke("security:get-tokens"),
});
