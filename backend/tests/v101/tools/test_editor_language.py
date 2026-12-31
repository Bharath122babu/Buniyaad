"""The editor's language features against a scripted LSP server (every feature and failure path) and against
the real pyright language server (definition, references, hover, rename, symbols)."""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

from ff.devices.editor.edits import apply_text_edits, text_edits_of
from ff.devices.editor.language import LanguageTools, servers_from_env
from ff.devices.editor.lsp import from_lsp, to_lsp
from ff.tools.fs import FileTools
from ff.tools.spec import ToolError

FAKE = Path(__file__).with_name("fake_lsp.py")


def fake_server(**config) -> list[str]:
    return [sys.executable, str(FAKE), json.dumps(config)]


@pytest.fixture
def files(ws, scratch):
    return FileTools(ws, diagnose=None, scratch=scratch)


@pytest.fixture
def make(ws, files):
    made = []

    def build(**config):
        lang = LanguageTools(ws, files, servers={".py": fake_server(**config)})
        made.append(lang)
        return lang
    yield build
    for lang in made:
        lang.close()


@pytest.fixture
def code(ws):
    (ws / "shop.py").write_text("def total(items):   \n    return sum(items)\n\n\nclass Cart:\n"
                                "    def add(self, x):\n        return total([x])\n")
    (ws / "use.py").write_text("from shop import total\nimport unused_mod\n\nprint(total([1, 2]))\n")
    return ws


def test_positions_are_utf16():
    text = "x = '😀é' + y\n"
    pos = to_lsp(text, 1, 11)             # the y after an astral character
    assert pos == {"line": 0, "character": 11}
    assert from_lsp(text, pos) == (1, 11)
    with pytest.raises(ToolError, match="outside the file"):
        to_lsp(text, 9, 1)
    with pytest.raises(ToolError, match="outside line"):
        to_lsp(text, 1, 99)


def test_text_edits_apply_and_overlaps_are_refused():
    text = "a b c\nd e\n"
    edit = lambda l1, c1, l2, c2, t: {"range": {"start": {"line": l1, "character": c1},
                                                "end": {"line": l2, "character": c2}}, "newText": t}
    assert apply_text_edits(text, [edit(0, 2, 0, 3, "B"), edit(1, 0, 1, 1, "D")]) == "a B c\nD e\n"
    with pytest.raises(ToolError, match="overlapping"):
        apply_text_edits(text, [edit(0, 0, 0, 3, "x"), edit(0, 2, 0, 4, "y")])
    with pytest.raises(ToolError, match="creates, renames or deletes"):
        text_edits_of({"documentChanges": [{"kind": "delete", "uri": "file:///x"}]})


def test_definition_references_hover(make, code, ctx):
    lang = make()
    lang.document_symbols(ctx, "shop.py")         # the fake server knows only files it was sent
    d = lang.definition(ctx, "use.py", 4, 8)
    assert d["definitions"] == [{"path": "shop.py", "line": 1, "col": 5, "end_line": 1, "end_col": 10,
                                 "external": False, "preview": "def total(items):"}]
    refs = lang.references(ctx, "shop.py", 1, 6)
    assert refs["count"] >= 2 and {r["path"] for r in refs["references"]} >= {"shop.py"}
    h = lang.hover(ctx, "shop.py", 5, 8)
    assert h["text"] == "**Cart**: a name"


def test_symbols(make, code, ctx):
    lang = make()
    syms = lang.document_symbols(ctx, "shop.py")["symbols"]
    assert [(s["name"], s["kind"], s["depth"], s["container"]) for s in syms] == [
        ("total", "function", 0, None), ("Cart", "class", 0, None), ("add", "method", 1, "Cart")]
    lang.document_symbols(ctx, "use.py")
    ws_syms = lang.workspace_symbols(ctx, "total")
    assert ws_syms["symbols"] and not any(s["external"] for s in ws_syms["symbols"])
    with_ext = lang.workspace_symbols(ctx, "total", include_external=True)
    assert any(s["external"] for s in with_ext["symbols"])


def test_rename_across_files_with_dry_run(make, code, ws, files, ctx):
    lang = make()
    lang.document_symbols(ctx, "use.py")          # the fake server knows only files it was sent
    preview = lang.rename(ctx, "shop.py", 1, 5, "grand_total", dry_run=True)
    assert preview["dry_run"] and not preview["applied"] and {f["path"] for f in preview["files"]} == {"shop.py", "use.py"}
    assert "total" in (ws / "shop.py").read_text().split("(")[0]
    done = lang.rename(ctx, "shop.py", 1, 5, "grand_total")
    assert done["applied"] and "def grand_total(items)" in (ws / "shop.py").read_text()
    assert "from shop import grand_total" in (ws / "use.py").read_text()
    assert files.state.before(ctx.run_id, "use.py").data.startswith(b"from shop import total")
    with pytest.raises(ToolError, match="nothing to rename"):
        lang.rename(ctx, "shop.py", 3, 1, "x")


def test_rename_refuses_resource_operations(make, code, ws, ctx):
    lang = make(mode="resource")
    with pytest.raises(ToolError, match="creates, renames or deletes files"):
        lang.rename(ctx, "shop.py", 1, 5, "grand_total")
    assert "def total" in (ws / "shop.py").read_text()


def test_stale_file_is_not_overwritten(make, code, ws, files, ctx):
    lang = make()
    files.specs()[0].handler(ctx, {"path": "shop.py"})        # fs.read records what the run saw
    (ws / "shop.py").write_text((ws / "shop.py").read_text() + "# changed by someone else\n")
    with pytest.raises(ToolError, match="modified since it was last read"):
        lang.rename(ctx, "shop.py", 1, 5, "grand_total")


def test_format(make, code, ws, ctx):
    lang = make()
    out = lang.format(ctx, "shop.py")
    assert out["applied"] and (ws / "shop.py").read_text().startswith("def total(items):\n")
    assert lang.format(ctx, "shop.py")["output"] == "no change"


def test_feature_not_offered(make, code, ctx):
    lang = make(caps={"hoverProvider": True})
    with pytest.raises(ToolError, match="does not offer document formatting"):
        lang.format(ctx, "shop.py")
    with pytest.raises(ToolError, match="does not offer rename"):
        lang.rename(ctx, "shop.py", 1, 5, "x")


def test_code_actions_edit_and_command(make, code, ws, ctx):
    lang = make()
    listed = lang.code_actions(ctx, "use.py", 2, 1)
    titles = [a["title"] for a in listed["actions"]]
    assert titles == ["Remove unused line", "Run the fixer"]
    assert listed["actions"][0]["fixes"] == ["unused name"] and listed["actions"][0]["has_edit"]
    assert listed["actions"][1]["has_command"] and not listed["actions"][1]["has_edit"]
    preview = lang.apply_code_action(ctx, "use.py", 2, 1, title="Remove unused line", dry_run=True)
    assert preview["files"][0]["deletions"] == 1 and "unused_mod" in (ws / "use.py").read_text()
    out = lang.apply_code_action(ctx, "use.py", 2, 1, title="Remove unused line")
    assert out["applied"] and "unused_mod" not in (ws / "use.py").read_text()
    fixed = lang.apply_code_action(ctx, "use.py", 1, 1, title="Run the fixer")
    assert fixed["applied"] and fixed["command"] == "fake.fix"
    assert (ws / "use.py").read_text().startswith("# fixed\n")
    with pytest.raises(ToolError, match="no such code action"):
        lang.apply_code_action(ctx, "use.py", 1, 1, title="Nope")
    with pytest.raises(ToolError, match="cannot be previewed"):
        lang.apply_code_action(ctx, "use.py", 1, 1, title="Run the fixer", dry_run=True)


def test_no_language_server(ws, files, ctx, monkeypatch):
    monkeypatch.setattr("ff.devices.editor.lsp.language_server", lambda suffix: None)
    (ws / "a.py").write_text("x = 1\n")
    lang = LanguageTools(ws, files, servers={})
    with pytest.raises(ToolError, match="no language server is installed for .py"):
        lang.hover(ctx, "a.py", 1, 1)
    (ws / "notes.txt").write_text("hello\n")
    with pytest.raises(ToolError, match="no language server is installed for .txt"):
        lang.document_symbols(ctx, "notes.txt")


def test_server_that_dies_is_reported(ws, files, ctx):
    (ws / "a.py").write_text("x = 1\n")
    lang = LanguageTools(ws, files, servers={".py": [sys.executable, "-c", "import sys; sys.exit(3)"]})
    with pytest.raises(ToolError, match="stopped"):
        lang.hover(ctx, "a.py", 1, 1)


def test_paths_are_guarded(make, code, ctx):
    lang = make()
    with pytest.raises(ToolError):
        lang.hover(ctx, "../etc/passwd", 1, 1)
    with pytest.raises(ToolError, match="File not found"):
        lang.hover(ctx, "missing.py", 1, 1)


def test_servers_from_env():
    assert servers_from_env({"FF_LSP_PY": "pylsp -v", "OTHER": "x"}) == {".py": ["pylsp", "-v"]}


def test_specs_and_tiers(make):
    specs = {s.name: s for s in make().specs()}
    assert {n for n, s in specs.items() if s.tier == "T1"} == {"editor.rename", "editor.format",
                                                               "editor.apply_code_action", "editor.run_task"}
    assert specs["editor.rename"].resource_ids({"path": "a.py"}) == ("file:a.py",)


# -- the real pyright language server ----------------------------------------------------------------------
needs_pyright = pytest.mark.skipif(shutil.which("pyright-langserver") is None, reason="pyright is not installed")


@pytest.fixture(scope="module")
def pyright_ws(tmp_path_factory):
    root = tmp_path_factory.mktemp("pyright") / "ws"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "__init__.py").write_text("")
    (root / "pkg" / "models.py").write_text(
        'class Invoice:\n    """A customer invoice."""\n\n    def total(self, tax: float) -> float:\n'
        '        return 100.0 * (1 + tax)\n')
    (root / "pkg" / "main.py").write_text(
        "from pkg.models import Invoice\n\n\ndef run() -> float:\n    inv = Invoice()\n"
        "    return inv.total(0.18)\n")
    return root


@pytest.fixture(scope="module")
def pyright(pyright_ws, tmp_path_factory):
    from ff.tools.fs.truncate import ScratchSpace
    files = FileTools(pyright_ws, diagnose=None, scratch=ScratchSpace(tmp_path_factory.mktemp("scratch")))
    lang = LanguageTools(pyright_ws, files, servers={".py": [shutil.which("pyright-langserver") or "x", "--stdio"]})
    yield lang
    lang.close()


@needs_pyright
def test_pyright_definition_hover_references(pyright, ctx):
    d = pyright.definition(ctx, "pkg/main.py", 5, 11)
    assert d["server"] == "pyright-langserver"
    assert [(x["path"], x["line"], x["col"]) for x in d["definitions"]] == [("pkg/models.py", 1, 7)]
    h = pyright.hover(ctx, "pkg/main.py", 6, 16)
    assert "def total(tax: float) -> float" in h["text"]
    refs = pyright.references(ctx, "pkg/models.py", 1, 7)
    assert {(r["path"], r["line"]) for r in refs["references"]} >= {("pkg/models.py", 1), ("pkg/main.py", 1),
                                                                   ("pkg/main.py", 5)}


@needs_pyright
def test_pyright_symbols(pyright, ctx):
    syms = pyright.document_symbols(ctx, "pkg/models.py")["symbols"]
    assert ("Invoice", "class") in {(s["name"], s["kind"]) for s in syms}
    assert any(s["name"] == "total" and s["container"] == "Invoice" for s in syms)
    found = pyright.workspace_symbols(ctx, "Invoice")
    assert any(s["path"] == "pkg/models.py" and s["kind"] == "class" for s in found["symbols"])


@needs_pyright
def test_pyright_rename_across_files(pyright, pyright_ws, ctx):
    out = pyright.rename(ctx, "pkg/models.py", 1, 7, "Bill")
    assert out["applied"] and {f["path"] for f in out["files"]} == {"pkg/models.py", "pkg/main.py"}
    assert (pyright_ws / "pkg" / "models.py").read_text().startswith("class Bill:")
    assert "from pkg.models import Bill" in (pyright_ws / "pkg" / "main.py").read_text()
    assert "inv = Bill()" in (pyright_ws / "pkg" / "main.py").read_text()
    after = pyright.definition(ctx, "pkg/main.py", 5, 11)     # the server saw the new text
    assert after["definitions"][0]["preview"] == "class Bill:"


@needs_pyright
def test_pyright_does_not_format(pyright, ctx):
    with pytest.raises(ToolError, match="does not offer document formatting"):
        pyright.format(ctx, "pkg/models.py")
