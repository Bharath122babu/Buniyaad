const http = require("node:http");
const { randomBytes, timingSafeEqual } = require("node:crypto");
const { pathToFileURL } = require("node:url");
const path = require("node:path");

function encryption(storage) {
  const available = async () => await storage.isAsyncEncryptionAvailable() &&
    (process.platform !== "linux" || ["gnome_libsecret", "kwallet", "kwallet5", "kwallet6"]
      .includes(storage.getSelectedStorageBackend()));
  return {
    id: "buniyaad-safe-storage-v1",
    isAvailable: available,
    encrypt: (value) => storage.encryptStringAsync(value),
    decrypt: async (value) => (await storage.decryptStringAsync(Buffer.from(value))).result,
  };
}

async function connect(sdk, electron, guard) {
  const { app, ipcMain, safeStorage, shell } = electron;
  const client = sdk.createChatGPT({
    appId: "buniyaad", appName: "Buniyaad", sendHostId: true, redirectPort: 0,
    storageDir: path.join(app.getPath("userData"), "chatgpt"),
    credentialEncryption: encryption(safeStorage),
    openBrowser: async (url) => {
      if (new URL(url).origin !== "https://auth.openai.com") throw Error("Unexpected login origin");
      await shell.openExternal(url);
    },
  });
  let model;
  async function session() {
    const state = await client.getSession();
    const allowed = state.status === "connected" && state.sharing;
    if (!allowed) model = undefined;
    return { connected: state.status === "connected", allowed,
      account: state.identity?.email || state.identity?.name, model: model?.displayName };
  }
  async function refresh() {
    const state = await session();
    if (state.allowed) {
      const models = await client.listModels({ signal: AbortSignal.timeout(15000) });
      model = models.find((m) => m.slug === model?.slug) || models[0];
    }
    return session();
  }
  ipcMain.handle("chatgpt", async (event, action) => {
    guard(event);
    if (action === "status") return session();
    if (action === "login") {
      const state = await session();
      await client.signIn({ reconsent: state.connected && !state.allowed });
      return refresh();
    }
    if (action === "disconnect") {
      model = undefined;
      await client.disconnect();
      return session();
    }
    if (action === "usage") return shell.openExternal(sdk.CHATGPT_USAGE_URL);
    throw Error("Unknown account action");
  });
  // Only the spawned Python backend receives this per-process capability.
  const secret = randomBytes(32).toString("hex");
  const server = http.createServer(async (req, res) => {
    const key = Buffer.from(req.headers.authorization || "");
    const expected = Buffer.from("Bearer " + secret);
    if (req.method !== "POST" || req.url !== "/draft" || key.length !== expected.length ||
        !timingSafeEqual(key, expected)) return res.writeHead(403).end();
    try {
      let raw = "";
      req.setEncoding("utf8");
      for await (const part of req) {
        raw += part;
        if (raw.length > 8192) return res.writeHead(413).end();
      }
      const { instructions, input } = JSON.parse(raw);
      if (typeof instructions !== "string" || typeof input !== "string") return res.writeHead(400).end();
      const state = await session();
      if (!state.allowed || !model) return res.writeHead(401).end();
      const result = await client.streamResponse({
        model: model.slug, instructions, input, signal: AbortSignal.timeout(60000),
      });
      res.writeHead(200, { "Content-Type": "application/json" }).end(JSON.stringify({ text: result.text }));
    } catch (error) {
      res.writeHead(error.status === 429 ? 429 : 502).end();
    }
  });
  await new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", resolve);
  });
  app.on("before-quit", () => { client.cancelSignIn(); server.close(); });
  await refresh().catch(() => {});
  return { FF_CHATGPT_PORT: String(server.address().port), FF_CHATGPT_SECRET: secret };
}

async function start(electron, guard) {
  const dir = process.env.FF_CHATGPT_DEVKIT;
  if (!dir) return {};
  const sdk = await import(pathToFileURL(path.resolve(dir, "packages/local/dist/index.js")).href);
  return connect(sdk, electron, guard);
}
module.exports = { start, connect };
