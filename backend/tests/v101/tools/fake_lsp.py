"""A scripted stdio language server for the editor tests (run as a program, not imported by pytest).

Word-based answers over the documents the client opened: definition finds ``def <word>`` / ``class <word>``,
references and rename find every whole-word occurrence, formatting strips trailing spaces, diagnostics flag
lines containing "unused", code actions offer a quick fix (an edit) and a fixer (a command that makes the server
send workspace/applyEdit back). An optional JSON argument {"caps": {...}, "mode": "resource"} replaces the
capabilities, or makes rename return a file rename operation.
"""
import json
import re
import sys

DOCS = {}
CONFIG = json.loads(sys.argv[1]) if len(sys.argv) > 1 else {}
CAPS = CONFIG.get("caps") or {
    "definitionProvider": True, "referencesProvider": True, "hoverProvider": True,
    "documentSymbolProvider": True, "workspaceSymbolProvider": True,
    "renameProvider": {"prepareProvider": True}, "documentFormattingProvider": True,
    "codeActionProvider": {"resolveProvider": False}, "executeCommandProvider": {"commands": ["fake.fix"]},
    "textDocumentSync": 1}
MODE = CONFIG.get("mode", "")


def send(obj):
    raw = json.dumps({"jsonrpc": "2.0", **obj}).encode()
    sys.stdout.buffer.write(b"Content-Length: %d\r\n\r\n" % len(raw) + raw)
    sys.stdout.buffer.flush()


def read():
    headers = {}
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            sys.exit(0)
        if line in (b"\r\n", b"\n"):
            break
        k, _, v = line.decode().partition(":")
        headers[k.strip().lower()] = v.strip()
    return json.loads(sys.stdin.buffer.read(int(headers["content-length"])))


def word_at(uri, pos):
    line = DOCS[uri].split("\n")[pos["line"]]
    for m in re.finditer(r"\w+", line):
        if m.start() <= pos["character"] <= m.end():
            return m.group()
    return ""


def occurrences(word):
    for uri, text in DOCS.items():
        for n, line in enumerate(text.split("\n")):
            for m in re.finditer(rf"\b{re.escape(word)}\b", line):
                yield uri, {"start": {"line": n, "character": m.start()}, "end": {"line": n, "character": m.end()}}


def publish(uri):
    diags = [{"range": {"start": {"line": n, "character": 0}, "end": {"line": n, "character": len(line)}},
              "severity": 2, "message": "unused name", "source": "fake"}
             for n, line in enumerate(DOCS[uri].split("\n")) if "unused" in line]
    send({"method": "textDocument/publishDiagnostics", "params": {"uri": uri, "diagnostics": diags}})


def main():
    pending_command = None
    while True:
        msg = read()
        method, params, ident = msg.get("method"), msg.get("params") or {}, msg.get("id")
        if method is None:   # the client's answer to our workspace/applyEdit
            if pending_command is not None:
                send({"id": pending_command, "result": {"applied": msg.get("result", {}).get("applied")}})
                pending_command = None
            continue
        if method == "initialize":
            send({"id": ident, "result": {"capabilities": CAPS, "serverInfo": {"name": "fake"}}})
        elif method == "textDocument/didOpen":
            DOCS[params["textDocument"]["uri"]] = params["textDocument"]["text"]
            publish(params["textDocument"]["uri"])
        elif method == "textDocument/didChange":
            DOCS[params["textDocument"]["uri"]] = params["contentChanges"][-1]["text"]
            publish(params["textDocument"]["uri"])
        elif method == "textDocument/definition":
            word = word_at(params["textDocument"]["uri"], params["position"])
            found = [{"uri": u, "range": r} for u, r in occurrences(word)
                     if re.search(rf"(def|class) {re.escape(word)}\b", DOCS[u].split("\n")[r["start"]["line"]])]
            send({"id": ident, "result": found})
        elif method == "textDocument/references":
            word = word_at(params["textDocument"]["uri"], params["position"])
            send({"id": ident, "result": [{"uri": u, "range": r} for u, r in occurrences(word)]})
        elif method == "textDocument/hover":
            word = word_at(params["textDocument"]["uri"], params["position"])
            send({"id": ident, "result": {"contents": {"kind": "markdown", "value": f"**{word}**: a name"}}
                  if word else None})
        elif method == "textDocument/prepareRename":
            word = word_at(params["textDocument"]["uri"], params["position"])
            send({"id": ident, "result": {"placeholder": word} if word else None})
        elif method == "textDocument/rename":
            word = word_at(params["textDocument"]["uri"], params["position"])
            changes = {}
            for u, r in occurrences(word):
                changes.setdefault(u, []).append({"range": r, "newText": params["newName"]})
            if MODE == "resource":
                send({"id": ident, "result": {"documentChanges": [
                    {"kind": "rename", "oldUri": params["textDocument"]["uri"], "newUri": "file:///tmp/x.py"}]}})
            else:
                send({"id": ident, "result": {"changes": changes}})
        elif method == "textDocument/formatting":
            uri = params["textDocument"]["uri"]
            edits = []
            for n, line in enumerate(DOCS[uri].split("\n")):
                stripped = line.rstrip()
                if stripped != line:
                    edits.append({"range": {"start": {"line": n, "character": len(stripped)},
                                            "end": {"line": n, "character": len(line)}}, "newText": ""})
            send({"id": ident, "result": edits})
        elif method == "textDocument/codeAction":
            uri = params["textDocument"]["uri"]
            actions = []
            for d in params["context"]["diagnostics"]:
                n = d["range"]["start"]["line"]
                actions.append({"title": "Remove unused line", "kind": "quickfix", "diagnostics": [d],
                                "isPreferred": True, "edit": {"changes": {uri: [{"range": {
                                    "start": {"line": n, "character": 0}, "end": {"line": n + 1, "character": 0}},
                                    "newText": ""}]}}})
            actions.append({"title": "Run the fixer", "kind": "source.fixAll",
                            "command": {"title": "fix", "command": "fake.fix", "arguments": [uri]}})
            send({"id": ident, "result": actions})
        elif method == "workspace/executeCommand":
            uri = params["arguments"][0]
            pending_command = ident
            send({"id": "s1", "method": "workspace/applyEdit", "params": {"edit": {"changes": {uri: [{
                "range": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 0}},
                "newText": "# fixed\n"}]}}}})
        elif method == "textDocument/documentSymbol":
            uri = params["textDocument"]["uri"]
            symbols = []
            for n, line in enumerate(DOCS[uri].split("\n")):
                m = re.match(r"(\s*)(def|class) (\w+)", line)
                if m:
                    rng = {"start": {"line": n, "character": len(m.group(1))}, "end": {"line": n, "character": len(line)}}
                    sym = {"name": m.group(3), "kind": 5 if m.group(2) == "class" else 12, "range": rng,
                           "selectionRange": rng, "children": []}
                    if m.group(1) and symbols:
                        sym["kind"] = 6
                        symbols[-1]["children"].append(sym)
                    else:
                        symbols.append(sym)
            send({"id": ident, "result": symbols})
        elif method == "workspace/symbol":
            out = []
            for u, r in occurrences(params["query"]):
                out.append({"name": params["query"], "kind": 12, "location": {"uri": u, "range": r}})
            out.append({"name": params["query"], "kind": 12, "location": {
                "uri": "file:///usr/lib/python3/typing.py", "range": {"start": {"line": 0, "character": 0},
                                                                     "end": {"line": 0, "character": 1}}}})
            send({"id": ident, "result": out})
        elif method == "shutdown":
            send({"id": ident, "result": None})
        elif method == "exit":
            sys.exit(0)
        elif ident is not None:
            send({"id": ident, "error": {"code": -32601, "message": f"unknown {method}"}})


if __name__ == "__main__":
    main()
