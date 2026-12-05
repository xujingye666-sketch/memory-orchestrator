// The few desktop abilities the sandboxed page may use: pick a folder, and hear of and install an update.
const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("memoryDesktop", {
  pickFolder: (start) => ipcRenderer.invoke("pick-folder", start),
  onUpdate: (listener) => {
    ipcRenderer.on("update", (_event, update) => listener(update));
    ipcRenderer.send("update-listening");
  },
  installUpdate: () => ipcRenderer.send("install-update")
});
