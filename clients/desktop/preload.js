const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("DLNativeBridge", {
  isDesktopApp: true,
  platform: process.platform,
  notify: (payload) => {
    try {
      ipcRenderer.send("dl-notify", {
        title: String(payload?.title || "小飞鱼"),
        body: String(payload?.body || ""),
        url: String(payload?.url || "/"),
        tag: String(payload?.tag || "dl-notice"),
      });
    } catch (_) {}
  },
  setBadgeCount: (count) => {
    try {
      ipcRenderer.send("dl-badge", Number(count || 0));
    } catch (_) {}
  },
});

ipcRenderer.on("dl-navigate-view", (_event, url) => {
  try {
    const parsed = new URL(url, window.location.origin);
    const view = parsed.searchParams.get("view");
    if (view) {
      const btn = document.querySelector(`.nav-btn[data-view="${view}"]`);
      if (btn) {
        btn.click();
        return;
      }
    }
    if (parsed.pathname && parsed.pathname !== window.location.pathname) {
      window.location.href = parsed.toString();
    }
  } catch (_) {}
});
