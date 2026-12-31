const fs = require("node:fs"),
  path = require("node:path"),
  cp = require("node:child_process");
const commands = new Map([
  ["opencode", ["run", "Follow the instructions on stdin."]],
  ["claude", ["-p"]],
  ["codex", ["exec", "-"]],
  ["gemini", ["-p", "Follow the instructions on stdin."]],
]);
const windows = process.platform === "win32";
function resolve(name, root) {
  if (!commands.has(name)) throw Error("Unknown tool");
  for (const dir of (process.env.PATH || "").split(path.delimiter)) {
    if (!path.isAbsolute(dir)) continue;
    for (const suffix of windows ? [".exe", ".cmd"] : [""]) {
      try {
        const file = fs.realpathSync(path.join(dir, name + suffix));
        if (
          !path.relative(root, file).startsWith(".." + path.sep) &&
          !path.isAbsolute(path.relative(root, file))
        )
          continue;
        fs.accessSync(file, fs.constants.X_OK);
        if (
          fs.statSync(file).isFile() &&
          (!windows || !/[%"&|<>^!\r\n]/.test(file))
        )
          return file;
      } catch {}
    }
  }
  throw Error(
    name +
      " was not found on PATH outside the project. Install and sign in first.",
  );
}
function run(file, name, cwd, prompt, stream = () => {}) {
  const args = commands.get(name);
  if (!args) throw Error("Unsupported tool");
  const cmd = windows && file.toLowerCase().endsWith(".cmd");
  const exe = cmd
    ? path.join(process.env.SystemRoot, "System32", "cmd.exe")
    : file;
  const child = cp.spawn(
    exe,
    cmd
      ? [
          "/d",
          "/s",
          "/c",
          '""' + file + '" ' + args.map((a) => '"' + a + '"').join(" ") + '"',
        ]
      : args,
    {
      cwd,
      windowsVerbatimArguments: cmd,
      windowsHide: true,
      detached: !windows,
      shell: false,
    },
  );
  let out = "",
    stopped = false;
  function stop() {
    if (stopped || child.exitCode !== null || !child.pid) return;
    stopped = true;
    if (windows)
      cp.spawn(
        path.join(process.env.SystemRoot, "System32", "taskkill.exe"),
        ["/pid", String(child.pid), "/t", "/f"],
        { windowsHide: true },
      ).on("error", () => {});
    else
      try {
        process.kill(-child.pid, "SIGKILL");
      } catch {}
  }
  const result = new Promise((ok, fail) => {
    const timer = setTimeout(stop, 300000);
    for (const s of [child.stdout, child.stderr])
      s.setEncoding("utf8").on("data", (d) => {
        out = (out + d).slice(-48000);
        stream(out);
      });
    child.once("error", (e) => {
      clearTimeout(timer);
      fail(e);
    });
    child.once("close", (code) => {
      clearTimeout(timer);
      ok((stopped ? "Stopped" : "Exit " + code) + " · " + name + "\n" + out);
    });
    child.stdin.on("error", () => {});
    child.stdin.end(prompt + "\n");
  });
  return { stop, result };
}
module.exports = { run, resolve };
