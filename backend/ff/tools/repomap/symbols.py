"""Top-level symbols and referenced identifiers of one source file: Python through ``ast``, TS/JS through a
small scanner written for this map.

The TS/JS scanner blanks comments, string and template-literal text and regular-expression literals (keeping
line breaks, and keeping the code inside ``${...}``), then reads declarations at brace depth 0 (functions,
classes, interfaces, types, enums, exported or upper-case constants, arrow functions) and method declarations
at depth 1 inside a class body. It is not a full parser: it reads ordinary, formatted code correctly, and on
unusual code it may miss a symbol, never invent text that is not in the file.
"""
from __future__ import annotations

import ast
import re
from collections import Counter
from dataclasses import dataclass, field

PYTHON = {".py", ".pyi"}
SCRIPT = {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"}
SIGNATURE_CHARS = 160


@dataclass
class Symbol:
    name: str
    kind: str              # function, class, method, constant, interface, type, enum
    line: int
    signature: str
    parent: str | None = None


@dataclass
class FileSymbols:
    rel: str
    lang: str
    defs: list[Symbol] = field(default_factory=list)
    refs: Counter = field(default_factory=Counter)
    error: str | None = None

    def to_json(self) -> dict:
        return {"rel": self.rel, "lang": self.lang, "error": self.error, "refs": dict(self.refs),
                "defs": [[s.name, s.kind, s.line, s.signature, s.parent] for s in self.defs]}

    @classmethod
    def from_json(cls, data: dict) -> FileSymbols:
        return cls(data["rel"], data["lang"], [Symbol(*d) for d in data["defs"]], Counter(data["refs"]),
                   data.get("error"))


def _clip(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= SIGNATURE_CHARS else text[:SIGNATURE_CHARS - 3] + "..."


# -- Python ---------------------------------------------------------------------------------------------
def _py_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    try:
        args = ast.unparse(node.args)
        returns = f" -> {ast.unparse(node.returns)}" if node.returns is not None else ""
    except (ValueError, AttributeError):   # unparse is defensive: a malformed node keeps its bare name
        args, returns = "...", ""
    return _clip(f"{prefix} {node.name}({args}){returns}")


def _py_class(node: ast.ClassDef) -> str:
    try:
        bases = ", ".join(ast.unparse(b) for b in [*node.bases, *node.keywords])
    except (ValueError, AttributeError):
        bases = ""
    return _clip(f"class {node.name}({bases})" if bases else f"class {node.name}")


def _py_targets(node: ast.stmt) -> list[str]:
    if isinstance(node, ast.Assign):
        return [t.id for t in node.targets if isinstance(t, ast.Name)]
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return [node.target.id]
    if isinstance(node, ast.TypeAlias) and isinstance(node.name, ast.Name):
        return [node.name.id]
    return []


def python_symbols(rel: str, text: str) -> FileSymbols:
    out = FileSymbols(rel, "python")
    try:
        tree = ast.parse(text, filename=rel)
    except (SyntaxError, ValueError) as e:
        out.error = f"{type(e).__name__}: {getattr(e, 'msg', e)}"
        return out
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.defs.append(Symbol(node.name, "function", node.lineno, _py_signature(node)))
        elif isinstance(node, ast.ClassDef):
            out.defs.append(Symbol(node.name, "class", node.lineno, _py_class(node)))
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out.defs.append(Symbol(item.name, "method", item.lineno, _py_signature(item), node.name))
        else:
            for name in _py_targets(node):
                public_annotated = isinstance(node, (ast.AnnAssign, ast.TypeAlias)) and not name.startswith("_")
                if name.isupper() or public_annotated:
                    try:
                        value = ast.unparse(node)
                    except (ValueError, AttributeError):
                        value = name
                    out.defs.append(Symbol(name, "constant", node.lineno, _clip(value.split("=")[0].strip())))
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            out.refs[node.id] += 1
        elif isinstance(node, ast.Attribute):
            out.refs[node.attr] += 1
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                out.refs[alias.name] += 1
            for part in (node.module or "").split("."):
                if part:
                    out.refs[part] += 1
        elif isinstance(node, ast.Import):
            for alias in node.names:
                for part in alias.name.split("."):
                    out.refs[part] += 1
    for d in out.defs:   # a definition is not a reference to itself
        if out.refs.get(d.name):
            out.refs[d.name] -= 1
            if out.refs[d.name] <= 0:
                del out.refs[d.name]
    return out


# -- TypeScript / JavaScript ------------------------------------------------------------------------------
_REGEX_BEFORE = set("(,=:[!&|?{};+-*%<>~^") | {""}
_KEYWORDS = frozenset(
    ["abstract", "any", "as", "async", "await", "boolean", "break", "case", "catch", "class", "const", "constructor", "continue", "debugger", "declare", "default", "delete", "do", "else", "enum", "export", "extends", "false", "finally", "for", "from", "function", "get", "if", "implements", "import", "in", "instanceof", "interface", "is", "keyof", "let", "module", "namespace", "never", "new", "null", "number", "object", "of", "private", "protected", "public", "readonly", "return", "set", "static", "string", "super", "switch", "symbol", "this", "throw", "true", "try", "type", "typeof", "undefined", "unique", "unknown", "var", "void", "while", "with", "yield"])


def blank_script(text: str) -> str:
    """``text`` with comments, string/template text and regex literals replaced by spaces (newlines kept)."""
    out: list[str] = []
    i, n = 0, len(text)
    stack: list[int] = []     # brace depth at each open ${ of a template literal
    depth = 0
    last = ""                 # last significant character emitted as code

    def blank(chunk: str) -> str:
        return re.sub(r"[^\n]", " ", chunk)

    while i < n:
        c = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if c == "/" and nxt == "/":
            end = text.find("\n", i)
            end = n if end < 0 else end
            out.append(blank(text[i:end]))
            i = end
            continue
        if c == "/" and nxt == "*":
            end = text.find("*/", i + 2)
            end = n if end < 0 else end + 2
            out.append(blank(text[i:end]))
            i = end
            continue
        if c in "'\"":
            j = i + 1
            while j < n and text[j] != c and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            closed = j < n and text[j] == c
            out.append(c + blank(text[i + 1:j]) + (c if closed else ""))
            i = j + 1 if closed else j      # an unterminated string ends at the line break, which is kept
            last = c
            continue
        if c == "`" or (c == "}" and stack and stack[-1] == depth):
            if c == "}":
                stack.pop()
            j = i + 1
            while j < n:
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == "`":
                    break
                if text[j] == "$" and j + 1 < n and text[j + 1] == "{":
                    break
                j += 1
            out.append(c + blank(text[i + 1:j]))
            if j < n and text[j] == "$":
                out.append("${")
                stack.append(depth)
                i = j + 2
                last = "{"
            else:
                out.append("`" if j < n else "")
                i = j + 1
                last = "`"
            continue
        if c == "/" and last in _REGEX_BEFORE:
            j, in_class = i + 1, False
            while j < n and text[j] != "\n":
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == "[":
                    in_class = True
                elif text[j] == "]":
                    in_class = False
                elif text[j] == "/" and not in_class:
                    break
                j += 1
            if j < n and text[j] == "/":
                out.append(" " * (j + 1 - i))
                i = j + 1
                while i < n and text[i].isalpha():   # flags
                    out.append(" ")
                    i += 1
                last = "x"
                continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        out.append(c)
        if not c.isspace():
            last = c if not (c.isalnum() or c in "_$") else "x"
        i += 1
    return "".join(out)


_FUNC = re.compile(r"^(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*"
                   r"(<[^>{]*>)?\s*\(")
_CLASS = re.compile(r"^(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)([^{]*)")
_TYPELIKE = re.compile(r"^(?:export\s+)?(?:declare\s+)?(?:const\s+)?(interface|type|enum)\s+([A-Za-z_$][\w$]*)")
_VAR = re.compile(r"^(export\s+)?(?:declare\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(:[^=]*)?=\s*(.*)$")
_ARROW = re.compile(r"^(?:async\s+)?(?:<[^>]*>\s*)?(\([^)]*\)|[A-Za-z_$][\w$]*)\s*(:\s*[^=]+)?=>")
_METHOD = re.compile(r"^(?:(?:public|private|protected|static|readonly|override|abstract|async|declare|get|set)\s+)*"
                     r"\*?\s*(#?[A-Za-z_$][\w$]*)\s*(<[^>]*>)?\s*\(")
_NOT_METHODS = frozenset({"if", "for", "while", "switch", "catch", "return", "function", "with", "super", "new",
                          "typeof", "await", "yield", "throw", "else", "do"})
_IDENT = re.compile(r"[A-Za-z_$][\w$]*")


def _params(code: str, start: int) -> str:
    """The text from an opening parenthesis at ``start`` to its match (same line run), for a signature."""
    depth = 0
    for j in range(start, min(len(code), start + 400)):
        if code[j] == "(":
            depth += 1
        elif code[j] == ")":
            depth -= 1
            if depth == 0:
                return code[start:j + 1]
    return code[start:start + 60] + "..."


def script_symbols(rel: str, text: str) -> FileSymbols:
    lang = "typescript" if rel.endswith((".ts", ".tsx", ".mts", ".cts")) else "javascript"
    out = FileSymbols(rel, lang)
    code = blank_script(text)
    lines = code.split("\n")
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line) + 1)
    depth = 0
    class_stack: list[tuple[str, int]] = []   # (class name, depth of its body)
    pending_class: str | None = None
    for number, line in enumerate(lines, 1):
        stripped = line.strip()
        start_depth = depth
        if stripped:
            if start_depth == 0:
                if m := _FUNC.match(stripped):
                    begin = offsets[number - 1] + line.index(stripped) + stripped.index("(", m.end() - 1)
                    sig = stripped[:m.start(1)] + m.group(1) + (m.group(2) or "") + _params(code, begin)
                    out.defs.append(Symbol(m.group(1), "function", number, _clip(sig)))
                elif m := _CLASS.match(stripped):
                    out.defs.append(Symbol(m.group(1), "class", number,
                                           _clip(f"class {m.group(1)}{m.group(2).rstrip()}")))
                    pending_class = m.group(1)
                elif m := _TYPELIKE.match(stripped):
                    out.defs.append(Symbol(m.group(2), m.group(1), number, _clip(stripped.split("{")[0].split("=")[0])))
                elif m := _VAR.match(stripped):
                    exported, name, value = bool(m.group(1)), m.group(2), m.group(4)
                    if a := _ARROW.match(value):
                        out.defs.append(Symbol(name, "function", number, _clip(f"const {name} = {a.group(0)}")))
                    elif exported or name.isupper():
                        out.defs.append(Symbol(name, "constant", number, _clip(f"const {name}")))
            elif (class_stack and start_depth == class_stack[-1][1] and (m := _METHOD.match(stripped))
                  and m.group(1) not in _NOT_METHODS):
                begin = offsets[number - 1] + line.index(stripped) + stripped.index("(", m.end() - 1)
                sig = stripped[:m.end(1)] + (m.group(2) or "") + _params(code, begin)
                out.defs.append(Symbol(m.group(1), "method", number, _clip(sig), class_stack[-1][0]))
        for ch in line:
            if ch == "{":
                depth += 1
                if pending_class is not None:
                    class_stack.append((pending_class, depth))
                    pending_class = None
            elif ch == "}":
                if class_stack and class_stack[-1][1] == depth:
                    class_stack.pop()
                depth = max(0, depth - 1)
    defined = Counter(d.name for d in out.defs)
    for word in _IDENT.findall(code):
        if word not in _KEYWORDS:
            out.refs[word] += 1
    for name, count in defined.items():
        out.refs[name] -= count
        if out.refs[name] <= 0:
            del out.refs[name]
    return out


def file_symbols(rel: str, text: str) -> FileSymbols | None:
    suffix = "." + rel.rsplit(".", 1)[-1].lower() if "." in rel else ""
    if suffix in PYTHON:
        return python_symbols(rel, text)
    if suffix in SCRIPT:
        return script_symbols(rel, text)
    return None
