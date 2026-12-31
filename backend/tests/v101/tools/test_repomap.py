"""repo.map: symbol extraction (Python and TS/JS), ranking from the focus files, the token budget and the cache."""
from __future__ import annotations

import os
import time

import pytest

from ff.tools.repomap import RepoMap, estimate_tokens
from ff.tools.repomap.symbols import blank_script, python_symbols, script_symbols
from ff.tools.spec import ToolError


def test_python_symbols():
    rec = python_symbols("m.py", (
        "import os\nfrom pkg.util import helper\n\nLIMIT = 10\n_private = 1\nname: str = 'x'\n\n"
        "class Store(Base, metaclass=Meta):\n    def get(self, key: str) -> int:\n        return helper(key)\n"
        "    async def put(self, key, value=None): ...\n\n"
        "def top(a, *args, b=2, **kw) -> list[int]:\n    return os.path.join(a)\n"))
    got = [(s.name, s.kind, s.line, s.parent) for s in rec.defs]
    assert got == [("LIMIT", "constant", 4, None), ("name", "constant", 6, None), ("Store", "class", 8, None),
                   ("get", "method", 9, "Store"), ("put", "method", 11, "Store"), ("top", "function", 13, None)]
    sigs = {s.name: s.signature for s in rec.defs}
    assert sigs["Store"] == "class Store(Base, metaclass=Meta)"
    assert sigs["get"] == "def get(self, key: str) -> int"
    assert sigs["put"] == "async def put(self, key, value=None)"
    assert sigs["top"] == "def top(a, *args, b=2, **kw) -> list[int]"
    assert rec.refs["helper"] == 2 and rec.refs["join"] == 1 and "top" not in rec.refs


def test_python_syntax_error_is_reported_not_raised():
    rec = python_symbols("bad.py", "def broken(:\n")
    assert rec.defs == [] and rec.error.startswith("SyntaxError")


def test_blank_script_keeps_lines_and_template_code():
    src = ("const a = 'x { y'; // a { comment\n/* block\n { */ const b = `t ${ fn({k: 1}) } {`;\n"
           "const re = /[{]\\//g; const c = 1 / 2;\n")
    out = blank_script(src)
    assert out.count("\n") == src.count("\n") and len(out) == len(src)
    assert "comment" not in out and "block" not in out and "x { y" not in out
    assert "fn({k: 1})" in out
    assert out.count("{") == out.count("}")
    assert "1 / 2" in out


def test_script_symbols_typescript():
    src = """import { db } from './db';
export interface User { id: string; name: string }
export type Id = string | number;
export enum Color { Red, Green }
export const MAX_USERS = 100;
const local = 3;
export const fetchUser = async (id: Id): Promise<User> => {
  return db.get(id);
};
export default async function handler(req: Request, res: Response) {
  const inner = () => 1;
  if (req) { return fetchUser('1'); }
}
export class UserService extends Base {
  private cache = new Map();
  constructor(private repo: Repo) { super(); }
  async find(id: Id): Promise<User | null> {
    if (id) { return null; }
    return this.repo.get(id);
  }
  static create() { return new UserService(null); }
}
function helper(a, b) { return a + b }
"""
    rec = script_symbols("svc.ts", src)
    got = [(s.name, s.kind, s.parent) for s in rec.defs]
    assert got == [("User", "interface", None), ("Id", "type", None), ("Color", "enum", None),
                   ("MAX_USERS", "constant", None), ("fetchUser", "function", None), ("handler", "function", None),
                   ("UserService", "class", None), ("constructor", "method", "UserService"),
                   ("find", "method", "UserService"), ("create", "method", "UserService"),
                   ("helper", "function", None)]
    sigs = {s.name: s.signature for s in rec.defs}
    assert sigs["handler"] == "export default async function handler(req: Request, res: Response)"
    assert sigs["find"] == "async find(id: Id)"
    assert sigs["UserService"] == "class UserService extends Base"
    assert rec.refs["db"] >= 2 and "const" not in rec.refs


def _write(root, rel, text):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.fixture
def project(ws):
    _write(ws, "app/main.py", "from app.billing import charge_card\nfrom app.models import Invoice\n\n"
                              "def run():\n    inv = Invoice()\n    return charge_card(inv)\n")
    _write(ws, "app/billing.py", "from app.models import Invoice\n\ndef charge_card(inv: Invoice) -> bool:\n"
                                 "    return True\n\ndef refund(inv):\n    return False\n")
    _write(ws, "app/models.py", "class Invoice:\n    def total(self) -> int:\n        return 0\n")
    for i in range(30):
        _write(ws, f"app/unrelated_{i}.py", f"def unrelated_function_{i}(x, y, z):\n    return x\n")
    _write(ws, "web/api.ts", "export function chargeCard(id: string) { return fetch(id) }\n")
    _write(ws, ".hidden/secret.py", "def leaked(): pass\n")
    _write(ws, "node_modules/lib/index.js", "export function vendored() {}\n")
    return ws


def test_map_ranks_related_files_first(project, ctx):
    rm = RepoMap(project)
    out = rm.build(ctx, focus_files=["app/main.py"], max_tokens=2048)
    text = out["map"]
    assert "app/main.py:" not in text                      # focus files are already open
    first_two = [line for line in text.splitlines() if line.endswith(":")][:2]
    assert set(first_two) == {"app/billing.py:", "app/models.py:"}
    assert "│ def charge_card(inv: Invoice) -> bool" in text and "│     def total(self) -> int" in text
    assert "│ class Invoice" in text
    assert "leaked" not in text and "vendored" not in text
    assert out["files_considered"] == 34 and out["focus_files"] == ["app/main.py"]


def test_map_fits_the_token_budget(project, ctx):
    rm = RepoMap(project)
    small = rm.build(ctx, focus_files=["app/main.py"], max_tokens=64)
    assert small["tokens"] <= 64 and small["truncated"] and small["symbols_shown"] >= 1
    assert "charge_card" in small["map"]
    full = rm.build(ctx, focus_files=["app/main.py"], max_tokens=8192)
    assert not full["truncated"] and full["symbols_shown"] == full["symbols_total"]
    assert estimate_tokens(full["map"]) == full["tokens"]


def test_mentioned_names_and_query(project, ctx):
    rm = RepoMap(project)
    out = rm.build(ctx, query="fix refund for invoices", max_tokens=64)
    assert "refund" in out["map"]
    out = rm.build(ctx, mentioned=["unrelated_function_7"], max_tokens=64)
    assert "unrelated_function_7" in out["map"]
    out = rm.build(ctx, query="the bug is in billing.py", max_tokens=8192)
    assert "app/billing.py" in out["focus_files"]


def test_include_focus_and_folder(project, ctx):
    rm = RepoMap(project)
    out = rm.build(ctx, focus_files=["app/main.py"], include_focus=True, max_tokens=8192)
    assert "app/main.py:" in out["map"]
    web = rm.build(ctx, folder="web")
    assert web["files_considered"] == 1 and "export function chargeCard(id: string)" in web["map"]


def test_cache_by_mtime_and_on_disk(project, ctx, tmp_path):
    cache = tmp_path / "cache" / "map.json"
    rm = RepoMap(project, cache_path=cache)
    rm.build(ctx)
    assert rm.stats["parsed"] == 34 and cache.is_file()
    rm.build(ctx)
    assert rm.stats == {"parsed": 0, "cached": 34}
    target = project / "app" / "models.py"
    target.write_text("class Invoice:\n    def total(self) -> int:\n        return 0\n    def tax(self): ...\n")
    os.utime(target, ns=(time.time_ns(), time.time_ns() + 10_000_000))
    out = rm.build(ctx, max_tokens=8192)
    assert rm.stats["parsed"] == 1 and "def tax(self)" in out["map"]
    again = RepoMap(project, cache_path=cache)          # a new process reads the disk cache
    again.build(ctx)
    assert again.stats["parsed"] == 0
    (project / "app" / "unrelated_0.py").unlink()
    again.build(ctx)
    assert "app/unrelated_0.py" not in again._cache


def test_damaged_cache_is_rebuilt(project, ctx, tmp_path):
    cache = tmp_path / "map.json"
    cache.write_text("{not json")
    rm = RepoMap(project, cache_path=cache)
    assert rm.build(ctx)["files_considered"] == 34


def test_spec_and_limits(project, ctx):
    spec = RepoMap(project).specs()[0]
    assert spec.name == "repo.map" and spec.tier == "T0" and spec.hints.read_only
    out = spec.handler(ctx, {"focus_files": ["app/main.py"], "max_tokens": 300})
    assert out["tokens"] <= 300
    with pytest.raises(ToolError):
        spec.handler(ctx, {"focus_files": ["../etc/passwd"]})
    with pytest.raises(ToolError, match="max_tokens"):
        RepoMap(project).build(ctx, max_tokens=10)


def test_empty_workspace(ws, ctx):
    out = RepoMap(ws).build(ctx)
    assert out["map"] == "" and out["files_considered"] == 0 and out["note"]
