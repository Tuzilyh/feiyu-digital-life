const {
  app,
  BrowserWindow,
  Tray,
  Menu,
  Notification,
  ipcMain,
  shell,
  nativeImage,
} = require("electron");
const path = require("path");

const APP_URL = process.env.DL_APP_URL || "https://your-domain.example.com/";
const APP_ORIGIN = new URL(APP_URL).origin;

let mainWindow = null;
let tray = null;
let isQuitting = false;

app.setAppUserModelId("com.example.digitallife.desktop");

const gotSingleInstanceLock = app.requestSingleInstanceLock();
if (!gotSingleInstanceLock) {
  app.quit();
} else {
  app.on("second-instance", () => {
    showAndFocusWindow();
  });
}

function getAssetPath(name) {
  return path.join(__dirname, "assets", name);
}

function showAndFocusWindow(targetUrl = null) {
  if (!mainWindow) {
    createWindow();
  }
  if (mainWindow.isMinimized()) {
    mainWindow.restore();
  }
  mainWindow.show();
  mainWindow.focus();
  if (targetUrl) {
    try {
      mainWindow.webContents.send("dl-navigate-view", targetUrl);
    } catch (_) {}
  }
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1120,
    height: 760,
    minWidth: 420,
    minHeight: 600,
    title: "小飞鱼",
    icon: getAssetPath("icon.png"),
    backgroundColor: "#0e1320",
    autoHideMenuBar: true,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      backgroundThrottling: false,
    },
  });

  // External links (Bilibili, YouTube, X, articles) open in the user's default browser
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    try {
      const parsed = new URL(url);
      if (parsed.origin !== APP_ORIGIN) {
        shell.openExternal(url);
        return { action: "deny" };
      }
    } catch (_) {}
    return { action: "allow" };
  });

  mainWindow.webContents.on("will-navigate", (event, url) => {
    try {
      const parsed = new URL(url);
      if (parsed.origin !== APP_ORIGIN) {
        event.preventDefault();
        shell.openExternal(url);
      }
    } catch (_) {}
  });

  // Allow notifications and microphone permissions for the trusted app origin
  mainWindow.webContents.session.setPermissionRequestHandler(
    (webContents, permission, callback) => {
      try {
        const url = webContents.getURL();
        if (
          url.startsWith(APP_ORIGIN) &&
          ["notifications", "media", "audioCapture", "clipboard-read", "clipboard-sanitized-write"].includes(
            permission
          )
        ) {
          return callback(true);
        }
      } catch (_) {}
      return callback(false);
    }
  );

  // Minimize to system tray on window close so WebSocket & notifications stay alive
  mainWindow.on("close", (event) => {
    if (!isQuitting) {
      event.preventDefault();
      mainWindow.hide();
      if (process.platform === "win32" && tray && !global._trayHintShown) {
        global._trayHintShown = true;
        try {
          tray.displayBalloon({
            title: "小飞鱼已最小化到系统托盘",
            content: "后台保持连接中，收到新消息会自动推送通知。",
          });
        } catch (_) {}
      }
    }
  });

  mainWindow.loadURL(APP_URL);
}

function createTray() {
  const trayIcon = nativeImage.createFromPath(getAssetPath("tray.png"));
  tray = new Tray(trayIcon);
  tray.setToolTip("小飞鱼 — 数字生命");

  const buildMenu = () =>
    Menu.buildFromTemplate([
      {
        label: "打开小飞鱼",
        click: () => showAndFocusWindow(),
      },
      {
        label: "动态墙",
        click: () => showAndFocusWindow("/?view=moments"),
      },
      {
        label: "小客厅",
        click: () => showAndFocusWindow("/?view=group"),
      },
      { type: "separator" },
      {
        label: "刷新页面",
        click: () => {
          if (mainWindow) mainWindow.webContents.reload();
        },
      },
      {
        label: "窗口置顶",
        type: "checkbox",
        checked: mainWindow ? mainWindow.isAlwaysOnTop() : false,
        click: (menuItem) => {
          if (mainWindow) mainWindow.setAlwaysOnTop(menuItem.checked);
        },
      },
      { type: "separator" },
      {
        label: "退出小飞鱼",
        click: () => {
          isQuitting = true;
          app.quit();
        },
      },
    ]);

  tray.setContextMenu(buildMenu());
  tray.on("click", () => showAndFocusWindow());
  tray.on("double-click", () => showAndFocusWindow());
}

ipcMain.on("dl-notify", (_event, payload) => {
  if (!Notification.isSupported()) return;
  const title = payload?.title || "小飞鱼";
  const body = payload?.body || "";
  const url = payload?.url || "/";

  const notification = new Notification({
    title,
    body,
    icon: getAssetPath("icon.png"),
    silent: false,
  });

  notification.on("click", () => {
    showAndFocusWindow(url);
  });

  notification.show();
});

ipcMain.on("dl-badge", (_event, count) => {
  try {
    if (process.platform === "darwin" || process.platform === "linux") {
      app.setBadgeCount(Math.max(0, Number(count) || 0));
    }
  } catch (_) {}
});

app.whenReady().then(() => {
  createWindow();
  createTray();

  app.on("activate", () => {
    showAndFocusWindow();
  });
});

app.on("before-quit", () => {
  isQuitting = true;
});
