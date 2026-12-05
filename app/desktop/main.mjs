import { app, BrowserWindow, dialog, ipcMain, nativeImage, shell } from "electron/main";
import path from "node:path";
import { fileURLToPath } from "node:url";
import updater from "electron-updater";

const desktopRoot = path.dirname(fileURLToPath(import.meta.url));
const projectRoot = path.resolve(desktopRoot, "..");
const iconPath = path.join(projectRoot, "build", "icon.png");
const hasLock = app.requestSingleInstanceLock();

if (!hasLock) app.quit();

let service = null;
let mainWindow = null;
// The newest update news, sent again when the page starts listening: the check may finish before it loads.
let update = null;

function announce(next) {
  update = next;
  if (mainWindow && !mainWindow.isDestroyed()) mainWindow.webContents.send("update", update);
}

/** Releases on GitHub: ask once at start, download only when the user agrees, then restart into the new version. */
function watchUpdates() {
  const { autoUpdater } = updater;
  autoUpdater.autoDownload = false;
  autoUpdater.on("update-available", (info) => announce({ version: info.version, state: "available" }));
  autoUpdater.on("download-progress", (progress) => announce({ ...update, state: "downloading", percent: progress.percent }));
  autoUpdater.on("update-downloaded", () => {
    announce({ ...update, state: "ready" });
    setTimeout(() => autoUpdater.quitAndInstall(true, true), 1500);
  });
  autoUpdater.on("error", () => {}); // offline or GitHub unreachable: try again next start
  ipcMain.on("install-update", () => { void autoUpdater.downloadUpdate().catch(() => announce({ ...update, state: "available" })); });
  void autoUpdater.checkForUpdates().catch(() => {});
}

function showWindow() {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  if (mainWindow.isMinimized()) mainWindow.restore();
  mainWindow.show();
  mainWindow.focus();
}

function createWindow() {
  mainWindow = new BrowserWindow({
    title: "记忆统筹",
    width: 1440,
    height: 900,
    minWidth: 960,
    minHeight: 600,
    show: false,
    autoHideMenuBar: true,
    backgroundColor: "#ffffff",
    icon: nativeImage.createFromPath(iconPath),
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      preload: path.join(desktopRoot, "preload.cjs")
    }
  });

  const contents = mainWindow.webContents;
  const { url: localOrigin, token } = service;
  contents.session.webRequest.onBeforeSendHeaders({ urls: [`${localOrigin}/api/*`] }, (details, respond) => {
    const requestHeaders = details.requestHeaders;
    if (details.webContentsId === contents.id && new URL(details.url).origin === localOrigin) {
      requestHeaders["X-Memory-Access"] = token;
    }
    respond({ requestHeaders });
  });
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (url.startsWith("https://")) void shell.openExternal(url);
    return { action: "deny" };
  });
  mainWindow.webContents.on("will-navigate", (event, url) => {
    if (!service || new URL(url).origin !== service.url) event.preventDefault();
  });
  // The page blocks unloading while an editor holds unsaved text; ask before closing.
  mainWindow.webContents.on("will-prevent-unload", (event) => {
    const choice = dialog.showMessageBoxSync(mainWindow, {
      type: "question", buttons: ["关闭", "留下"], defaultId: 1, cancelId: 1, title: "记忆统筹", message: "有没保存的修改，关闭后会丢掉。确定关闭？"
    });
    if (choice === 0) event.preventDefault();
  });
  mainWindow.loadURL(service.url);
  mainWindow.once("ready-to-show", showWindow);
}

if (hasLock) {
  app.on("second-instance", showWindow);
  app.on("window-all-closed", () => app.quit());
  app.on("will-quit", async (event) => {
    if (!service) return;
    event.preventDefault();
    const current = service;
    service = null;
    await current.stop();
    app.quit();
  });

  ipcMain.handle("pick-folder", async (_event, start) => {
    const chosen = await dialog.showOpenDialog(mainWindow, { title: "选择记忆库文件夹", defaultPath: start || undefined,
      properties: ["openDirectory", "createDirectory"] });
    return chosen.canceled ? null : chosen.filePaths[0];
  });
  ipcMain.on("update-listening", () => { if (update) announce(update); });

  app.whenReady().then(async () => {
    app.setAppUserModelId("io.github.xujingye666-sketch.memory-orchestrator");
    process.env.MEMORY_ORCHESTRATOR_PORT = "0";
    // The installer puts the Runtime, host templates, Python and llama.cpp here; setup copies them into the home.
    if (app.isPackaged) process.env.MEMORY_ORCHESTRATOR_PAYLOAD = path.join(process.resourcesPath, "payload");
    try {
      const [{ startMemoryOrchestratorServer }, { config }] = await Promise.all([
        import("../server/app.mjs"),
        import("../server/config.mjs")
      ]);
      service = await startMemoryOrchestratorServer(config);
      createWindow();
      if (app.isPackaged) watchUpdates();
    } catch (reason) {
      dialog.showErrorBox("记忆统筹启动失败", reason instanceof Error ? reason.message : String(reason));
      app.quit();
    }
  });
}
