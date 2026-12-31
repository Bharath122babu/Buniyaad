const { test } = require("node:test"),
  assert = require("node:assert/strict"),
  fs = require("node:fs"),
  os = require("node:os"),
  path = require("node:path"),
  r = require("./runner.cjs");
test("only approved commands, literal stdin, selected cwd", async () => {
  assert.throws(() => r.resolve("bash", "/tmp"));
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "astra-"));
  try {
    const windows = process.platform === "win32";
    const file = path.join(dir, windows ? "stub.cmd" : "stub");
    const fixture = windows
      ? '@echo off\r\ncd\r\necho %~1 %~2\r\n"' + process.execPath + '" -e "process.stdin.pipe(process.stdout)"\r\n'
      : '#!/bin/sh\npwd\necho "$@"\ncat\n';
    fs.writeFileSync(file, fixture, { mode: 0o700 });
    for (const [name, arg] of Object.entries({
      codex: "exec -",
      claude: "-p",
      opencode: "run",
      gemini: "-p",
    })) {
      const chunks=[];
      const out = await r.run(file, name, dir, "$(echo fail)",s=>chunks.push(s)).result;
      assert.ok(chunks.at(-1).includes("$(echo fail)"));
      assert.ok(out.replace(/\r\n/g,"\n").includes(dir + "\n" + arg) && out.includes("$(echo fail)"));
    }
  } finally {
    fs.rmSync(dir, { recursive: true });
  }
});
