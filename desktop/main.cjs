const { app, BrowserWindow, ipcMain, dialog } = require("electron");
const { spawn } = require("node:child_process"),
  fs = require("node:fs"),
  path = require("node:path"),
  runner = require("./runner.cjs");
const base = "http://127.0.0.1:18573",
  root = path.resolve(__dirname, "..");
let liveOutput = "";
let win,
  server,
  folder,
  job,
  pending = false,
  quitting = false;
function guard(e) {
  if (
    !win ||
    e.sender !== win.webContents ||
    e.senderFrame !== win.webContents.mainFrame ||
    e.senderFrame.url.split("#")[0] !== base + "/projects" ||
    server?.exitCode !== null
  )
    throw Error("Open Projects first.");
}
ipcMain.handle("folder", async (e, name) => {
  guard(e);
  if (job || pending) throw Error("Finish current task first.");
  if (
    name &&
    (!/^[a-z0-9][a-z0-9 _-]{0,47}$/i.test(name) || name.endsWith(" "))
  )
    throw Error("Use a short project name.");
  const d = await dialog.showOpenDialog(win, {
    title: name ? "Choose parent for " + name : "Open trusted project",
    properties: ["openDirectory"],
  });
  if (d.canceled) return null;
  const parent = fs.realpathSync(d.filePaths[0]);
  if (name) fs.mkdirSync(path.join(parent, name));
  liveOutput = "";
  folder = name ? path.join(parent, name) : parent;
  return folder;
});
ipcMain.handle("job", async (e, r) => {
  guard(e);
  if (
    !folder ||
    r.folder !== folder ||
    job ||
    pending ||
    typeof r.prompt !== "string" ||
    !r.prompt.trim() ||
    r.prompt.length > 64000
  )
    throw Error(
      "Select a project and submit one task at a time (64k maximum).",
    );
  const file = runner.resolve(r.tool, folder);
  pending = true;
  try {
    const answer = await dialog.showMessageBox(win, {
      type: "warning",
      buttons: ["Cancel", "Run once"],
      defaultId: 0,
      cancelId: 0,
      message: "Run " + r.tool + " in " + folder + "?",
      detail:
        file +
        "\nThis CLI can read or change files, use provider credentials and send data externally. Use trusted folders only.\n\n" +
        r.prompt.slice(0, 1200) +
        (r.prompt.length > 1200 ? "… (see full input in Projects)" : ""),
    });
    if (answer.response !== 1) return "Cancelled before launch";
    guard(e);
    if (folder !== r.folder || fs.realpathSync(folder) !== folder)
      throw Error("Folder changed");
    liveOutput = "Starting " + r.tool + "…";
    job = runner.run(file, r.tool, folder, r.prompt, (text) => {
      liveOutput = text;
    });
    const result = await job.result;
    liveOutput = result;
    return result;
  } finally {
    job = null;
    pending = false;
  }
});
ipcMain.handle("output", (e) => {
  guard(e);
  return liveOutput;
});
ipcMain.handle("stop", (e) => {
  guard(e);
  job?.stop();
});
app.on("before-quit", () => {
  quitting = true;
  job?.stop();
  server?.kill();
});
app.on("window-all-closed", () => app.quit());
app
  .whenReady()
  .then(async () => {
    const cwd = path.join(root, "backend");
    const py = path.join(
      cwd,
      ".venv",
      process.platform === "win32" ? "Scripts/python.exe" : "bin/python",
    );
    if (!fs.existsSync(py))
      throw Error("Install backend dependencies first. See START-HERE.md.");
    const db = path
      .join(app.getPath("userData"), "astra.db")
      .replaceAll("\\", "/");
    const chatgpt = await require("./chatgpt.cjs").start(require("electron"), (event) => {
      if (!win || event.sender !== win.webContents || event.senderFrame !== win.webContents.mainFrame ||
          new URL(event.senderFrame.url).origin !== base ||
          !["/office", "/floor"].includes(new URL(event.senderFrame.url).pathname))
        throw Error("Open the office first.");
    });
    server = spawn(
      py,
      [
        "-m",
        "uvicorn",
        "ff.api.app:create_app",
        "--factory",
        "--host",
        "127.0.0.1",
        "--port",
        "18573",
      ],
      {
        cwd,
        stdio: ["ignore", "ignore", "pipe"],
        env: {
          ...process.env,
          ...chatgpt,
          FF_STATIC_DIR: path.join(root, "frontend/dist"),
          FF_DATABASE_URL: "sqlite:///" + db,
          FF_ENV: "production",
          FF_AGENT_OPERATORS: "",
        },
      },
    );
    let log = "";
    server.stderr.on("data", (b) => (log = (log + b).slice(-3000)));
    server.once("exit", () => {
      if (!quitting) {
        dialog.showErrorBox("Buniyaad backend closed", log);
        app.quit();
      }
    });
    for (let i = 0; i < 150; i++) {
      await new Promise((r) => setTimeout(r, 200));
      if (
        log.includes("Uvicorn running on") &&
        (await fetch(base + "/healthz")).ok
      )
        break;
      if (i === 149) throw Error("Startup timed out. " + log);
    }
    win = new BrowserWindow({
      width: 1380,
      height: 900,
      autoHideMenuBar: true,
      webPreferences: {
        preload: path.join(__dirname, "preload.cjs"),
        contextIsolation: true,
        sandbox: true,
        nodeIntegration: false,
      },
    });
    win.webContents.setWindowOpenHandler(({ url }) => {
      // Open only the local one-use pickup page in a separate browser profile.
      const pickup = base + "/order#";
      if (url.startsWith(pickup) && /^[A-Za-z0-9_-]{43}$/.test(url.slice(pickup.length))) {
        require("electron").shell.openExternal(url).catch(() =>
          dialog.showErrorBox("Buniyaad", "Copy the pickup link and open it in your browser."));
      }
      return { action: "deny" };
    });
    win.webContents.on("will-navigate", (e, url) => {
      if (new URL(url).origin !== base) e.preventDefault();
    });
    await win.loadURL(base + "/office");
  })
  .catch((e) => {
    dialog.showErrorBox("Buniyaad", e.message);
    app.quit();
  });

// Explicit multi-selection keeps export separate from the runner's working directory.
ipcMain.handle("outputs", async (e, dir) => {
  guard(e);
  if (!folder || dir !== folder || job || pending)
    throw Error("Select a folder and finish the current task first.");
  const d = await dialog.showOpenDialog(win, {
    title: "Select text outputs for Inbox",
    defaultPath: dir,
    properties: ["openFile", "multiSelections"],
  });
  if (d.canceled) return [];
  if (d.filePaths.length > 100) throw Error("Select at most 100 files.");
  let total = 0;
  return d.filePaths.map((p) => {
    const file = fs.realpathSync(p);
    const rel = path.relative(dir, file).split(path.sep).join("/");
    if (
      path.isAbsolute(rel) ||
      /(^|\/)(\.|node_modules\/|venv\/)|credential|password|secret|private.key/i.test(
        rel,
      ) ||
      !/[.](md|txt|html|css|jsx?|tsx?|json|py|rs|go|java|toml|ya?ml|sql|csv|c|cpp|h)$/i.test(
        rel,
      )
    )
      throw Error("Select supported text files inside the project.");
    const stat = fs.statSync(file);
    total += stat.size;
    if (!stat.isFile() || total > 1000000)
      throw Error("Only text files up to 1 MB combined.");
    return {
      path: rel,
      content: new TextDecoder("utf-8", { fatal: true }).decode(
        fs.readFileSync(file),
      ),
      purpose: "ZIP only",
      include: true,
    };
  });
});
