const { contextBridge, ipcRenderer } = require("electron");
contextBridge.exposeInMainWorld("astra", {
  chatgpt: (action) => ipcRenderer.invoke("chatgpt", action),
  pick: (name) => ipcRenderer.invoke("folder", name),
  outputs: (dir) => ipcRenderer.invoke("outputs", dir),
  run: (req) => ipcRenderer.invoke("job", req),
  output: () => ipcRenderer.invoke("output"),
  stop: () => ipcRenderer.invoke("stop"),
});
