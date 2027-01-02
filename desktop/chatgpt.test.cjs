const { test } = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const { connect } = require("./chatgpt.cjs");

test("only the backend can use an explicitly authorized plan", async (t) => {
  const app = new EventEmitter();
  app.getPath = () => ".";
  t.after(() => app.emit("before-quit"));
  let handler;
  let allowed = false;
  let calls = 0;
  const client = {
    getSession: async () => ({ status: "connected", sharing: allowed, credentials: "private" }),
    signIn: async () => { allowed = true; },
    listModels: async () => [{ slug: "test", displayName: "Test model" }],
    streamResponse: async ({ model, input }) => {
      assert.equal(model, "test");
      calls++;
      return { text: input };
    },
    disconnect: async () => { allowed = false; },
    cancelSignIn() {},
  };
  const env = await connect({ createChatGPT: () => client }, {
    app, ipcMain: { handle: (_, fn) => { handler = fn; } }, safeStorage: {}, shell: {},
  }, () => {});
  const send = (secret) => fetch("http://127.0.0.1:" + env.FF_CHATGPT_PORT + "/draft", {
    method: "POST", headers: { Authorization: "Bearer " + secret },
    body: JSON.stringify({ instructions: "Draft", input: "Public announcement" }),
  });
  assert.equal((await send("wrong")).status, 403);
  assert.equal((await send(env.FF_CHATGPT_SECRET)).status, 401);
  const state = await handler({}, "login");
  assert.equal(state.allowed, true);
  assert.equal(state.credentials, undefined);
  assert.equal((await (await send(env.FF_CHATGPT_SECRET)).json()).text, "Public announcement");
  await handler({}, "disconnect");
  assert.equal((await send(env.FF_CHATGPT_SECRET)).status, 401);
  assert.equal(calls, 1);
});
