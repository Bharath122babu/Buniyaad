"""fs.read / fs.glob / fs.grep / fs.write / fs.edit against a real temporary workspace."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from ff.tools.fs import FileTools
from ff.tools.fs import grep as grep_module
from ff.tools.fs.truncate import ScratchSpace, truncate_output
from ff.tools.spec import ToolContext, ToolError

# -- read ----------------------------------------------------------------------------------------------

def test_read_numbers_lines_and_reports_end(ws, tool):
    (ws / "a.txt").write_text("one\ntwo\nthree\n")
    out = tool("fs.read", path="a.txt")
    assert out["content"].splitlines()[:3] == ["1: one", "2: two", "3: three"]
    assert "(End of file - total 3 lines)" in out["content"]
    assert out["total_lines"] == 3 and out["next_offset"] is None


def test_read_offset_limit_and_continuation(ws, tool):
    (ws / "big.txt").write_text("".join(f"line {i}\n" for i in range(1, 5001)))
    first = tool("fs.read", path="big.txt")
    assert first["start"] == 1 and first["end"] == 2000 and first["next_offset"] == 2001
    assert "Use offset=2001 to continue" in first["content"]
    page = tool("fs.read", path="big.txt", offset=4990, limit=5)
    assert page["content"].splitlines()[0] == "4990: line 4990" and page["end"] == 4994
    with pytest.raises(ToolError, match="out of range"):
        tool("fs.read", path="big.txt", offset=6000)


def test_read_caps_long_lines_and_total_bytes(ws, tool):
    (ws / "wide.txt").write_text(("x" * 3000 + "\n") * 40)
    out = tool("fs.read", path="wide.txt")
    first = out["content"].splitlines()[0]
    assert first.endswith("... (line truncated to 2000 chars)") and len(first) < 2100
    assert "Output capped at 50 KB" in out["content"]
    assert out["end"] < 40 and out["next_offset"] == out["end"] + 1


def test_read_directory_lists_allowed_entries_only(ws, tool):
    (ws / "src").mkdir()
    (ws / "main.py").write_text("")
    (ws / ".env").write_text("KEY=secret")
    (ws / ".git").mkdir()
    (ws / "node_modules").mkdir()
    out = tool("fs.read", path=".")
    assert out["kind"] == "directory" and out["entries"] == ["main.py", "src/"]


def test_read_refuses_binary_secrets_traversal_and_symlinks(ws, tool, tmp_path):
    (ws / "img.png").write_bytes(b"\x89PNG\r\n\x00\x00")
    with pytest.raises(ToolError, match="binary"):
        tool("fs.read", path="img.png")
    (ws / ".env").write_text("KEY=1")
    for bad in (".env", "../outside.txt", str(tmp_path / "outside.txt"), "credentials.json"):
        with pytest.raises(ToolError):
            tool("fs.read", path=bad)
    (tmp_path / "target.txt").write_text("outside")
    os.symlink(tmp_path / "target.txt", ws / "link.txt")
    with pytest.raises(ToolError, match="Symlinks"):
        tool("fs.read", path="link.txt")


def test_read_strips_bom_and_crlf(ws, tool):
    (ws / "w.txt").write_bytes(b"\xef\xbb\xbfhello\r\nworld\r\n")
    assert tool("fs.read", path="w.txt")["content"].splitlines()[:2] == ["1: hello", "2: world"]


# -- truncation spill ----------------------------------------------------------------------------------

def test_truncate_spills_to_scratch_and_fs_read_reads_it(tmp_path, tool, files, ctx):
    text = "\n".join(f"row {i}" for i in range(5000))
    out = truncate_output(text, files.state.scratch, ctx.run_id, "test")
    assert out["truncated"] and out["spilled_to"]
    assert out["text"].startswith("row 0\nrow 1") and "use fs.read" in out["text"].lower()
    assert "offset=2001" in out["text"]
    spilled = Path(out["spilled_to"])
    assert spilled.read_text() == text and spilled.is_relative_to(tmp_path / "scratch")
    page = tool("fs.read", path=str(spilled), offset=2001, limit=2)
    assert page["content"].splitlines()[:2] == ["2001: row 2000", "2002: row 2001"]
    other = ToolContext(run_id="run2", task_id="t", agent="Coder")
    with pytest.raises(ToolError):   # another run may not read this run's scratch file
        tool("fs.read", context=other, path=str(spilled))


def test_truncate_by_bytes_and_untruncated_passthrough(files, ctx):
    assert truncate_output("short", files.state.scratch, ctx.run_id, "x") == {
        "text": "short", "truncated": False, "spilled_to": None}
    out = truncate_output("y" * 60_000, files.state.scratch, ctx.run_id, "x")
    assert out["truncated"]


def test_end_run_removes_scratch(files, ctx):
    path = files.state.scratch.spill(ctx.run_id, "x", "data")
    files.state.end_run(ctx.run_id)
    assert not path.exists()


# -- glob ----------------------------------------------------------------------------------------------

def test_glob_by_name_and_by_path(ws, tool):
    (ws / "src" / "pkg").mkdir(parents=True)
    (ws / "src" / "pkg" / "m.py").write_text("")
    (ws / "src" / "n.ts").write_text("")
    (ws / "top.py").write_text("")
    (ws / ".venv").mkdir()
    (ws / ".venv" / "hidden.py").write_text("")
    assert sorted(tool("fs.glob", pattern="*.py")["files"]) == ["src/pkg/m.py", "top.py"]
    assert tool("fs.glob", pattern="src/**/*.py")["files"] == ["src/pkg/m.py"]
    assert tool("fs.glob", pattern="**/*.ts", path="src")["files"] == ["src/n.ts"]
    assert tool("fs.glob", pattern="*.rs")["output"] == "No files found"
    assert sorted(tool("fs.glob", pattern="**/*.py")["files"]) == ["src/pkg/m.py", "top.py"]
    assert tool("fs.glob", pattern="src/*.py")["files"] == []


# -- grep ----------------------------------------------------------------------------------------------

def _grep_tree(ws: Path) -> None:
    (ws / "src").mkdir()
    (ws / "src" / "a.py").write_text("def alpha():\n    return 'needle'\n")
    (ws / "src" / "b.js").write_text("const needle = 1;\n")
    (ws / "credentials.json").write_text('{"needle": "secret"}')
    (ws / ".env").write_text("needle=1")


@pytest.mark.parametrize("engine", ["ripgrep", "python"])
def test_grep_with_and_without_ripgrep(ws, tool, monkeypatch, engine):
    if engine == "python":
        monkeypatch.setattr(grep_module, "find_rg", lambda: None)
    elif grep_module.find_rg() is None:
        pytest.skip("ripgrep is not installed")
    _grep_tree(ws)
    out = tool("fs.grep", pattern="needle")
    assert out["engine"] == engine and out["matches"] == 2
    assert "src/a.py:" in out["output"] and "  Line 2:     return 'needle'" in out["output"]
    assert "credentials" not in out["output"] and ".env" not in out["output"]
    only_py = tool("fs.grep", pattern="needle", include="*.py")
    assert only_py["matches"] == 1 and "b.js" not in only_py["output"]
    assert tool("fs.grep", pattern=r"def \w+\(", path="src")["matches"] == 1
    assert tool("fs.grep", pattern="needle", path="src/b.js")["matches"] == 1
    assert tool("fs.grep", pattern="absent_term")["output"] == "No files found"


def test_grep_bad_regex(ws, tool, monkeypatch):
    (ws / "a.txt").write_text("x")
    monkeypatch.setattr(grep_module, "find_rg", lambda: None)
    with pytest.raises(ToolError, match="invalid regular expression"):
        tool("fs.grep", pattern="(unclosed")


def test_grep_many_matches_spill(ws, tool):
    (ws / "many.txt").write_text("".join(f"hit {i} " + "z" * 900 + "\n" for i in range(300)))
    out = tool("fs.grep", pattern="hit")
    assert out["matches"] == 300 and out["truncated"]
    assert out["spilled_to"] and "fs.read" in out["output"]


# -- write ---------------------------------------------------------------------------------------------

def test_write_creates_new_file_and_folders(ws, tool):
    out = tool("fs.write", path="new/dir/file.py", content="x = 1\n")
    assert out["created"] and (ws / "new/dir/file.py").read_text() == "x = 1\n"
    assert out["folders_created"] == ["new", "new/dir"] and out["additions"] == 1


def test_write_refuses_unread_and_stale_files(ws, tool):
    (ws / "a.py").write_text("old\n")
    with pytest.raises(ToolError, match="must read"):
        tool("fs.write", path="a.py", content="new\n")
    tool("fs.read", path="a.py")
    (ws / "a.py").write_text("changed by someone else\n")
    with pytest.raises(ToolError, match="modified since it was last read"):
        tool("fs.write", path="a.py", content="new\n")
    tool("fs.read", path="a.py")
    out = tool("fs.write", path="a.py", content="new\n")
    assert out["changed"] and (ws / "a.py").read_text() == "new\n"
    # its own write counts as seen: a second write needs no new read
    tool("fs.write", path="a.py", content="newer\n")
    assert (ws / "a.py").read_text() == "newer\n"


def test_write_keeps_permissions(ws, tool):
    script = ws / "run.sh"
    script.write_text("echo 1\n")
    script.chmod(0o755)
    tool("fs.read", path="run.sh")
    tool("fs.write", path="run.sh", content="echo 2\n")
    assert script.stat().st_mode & 0o777 == 0o755


def test_write_refuses_secret_and_dot_paths(tool):
    for bad in (".env", ".git/config", "a/../../x", "node_modules/x.js"):
        with pytest.raises(ToolError):
            tool("fs.write", path=bad, content="x")


def test_write_resources_name_the_file(files, ws):
    spec = {s.name: s for s in files.specs()}["fs.write"]
    assert spec.resource_ids({"path": "src/./a.py"}) == ("file:src/a.py",)
    assert spec.resource_ids({"path": str(ws / "b.py")}) == ("file:b.py",)
    assert spec.tier == "T1"


def test_stale_fencing_token_is_refused(tool):
    tool("fs.write", ToolContext("run1", "t", "Coder", fences={"file:f.txt": 5}), path="f.txt", content="a")
    tool("fs.read", path="f.txt")
    with pytest.raises(ToolError, match="stale lease"):
        tool("fs.write", ToolContext("run1", "t", "Coder", fences={"file:f.txt": 4}), path="f.txt", content="b")


# -- edit ----------------------------------------------------------------------------------------------

def test_edit_simple_and_diff(ws, tool, files, ctx):
    (ws / "m.py").write_text("def f():\n    return 1\n")
    out = tool("fs.edit", path="m.py", old_string="return 1", new_string="return 2")
    assert (ws / "m.py").read_text() == "def f():\n    return 2\n"
    assert out["output"] == "Edit applied successfully." and "-    return 1" in out["diff"]
    assert files.state.before(ctx.run_id, "m.py").data == b"def f():\n    return 1\n"


def test_edit_indentation_drift(ws, tool):
    (ws / "c.py").write_text("class C:\n    def m(self):\n        x = 1\n        return x\n")
    out = tool("fs.edit", path="c.py", old_string="x = 1\nreturn x", new_string="        x = 2\n        return x")
    assert (ws / "c.py").read_text() == "class C:\n    def m(self):\n        x = 2\n        return x\n"
    assert out["matched_by"] != "simple"


def test_edit_trailing_whitespace_drift(ws, tool):
    (ws / "t.py").write_text("a = 1    \nb = 2\t\n")
    tool("fs.edit", path="t.py", old_string="a = 1\nb = 2", new_string="a = 10\nb = 20")
    assert (ws / "t.py").read_text() == "a = 10\nb = 20\n"


def test_edit_preserves_crlf(ws, tool):
    (ws / "w.txt").write_bytes(b"alpha\r\nbeta\r\ngamma\r\n")
    tool("fs.edit", path="w.txt", old_string="alpha\nbeta", new_string="alpha\nBETA\nextra")
    assert (ws / "w.txt").read_bytes() == b"alpha\r\nBETA\r\nextra\r\ngamma\r\n"


def test_edit_preserves_bom(ws, tool):
    (ws / "b.txt").write_bytes(b"\xef\xbb\xbfkey = 1\n")
    tool("fs.edit", path="b.txt", old_string="key = 1", new_string="key = 2")
    assert (ws / "b.txt").read_bytes() == b"\xef\xbb\xbfkey = 2\n"


def test_edit_multiple_matches_not_found_and_replace_all(ws, tool):
    (ws / "d.py").write_text("x = 0\nx = 0\n")
    with pytest.raises(ToolError, match="Found multiple matches"):
        tool("fs.edit", path="d.py", old_string="x = 0", new_string="x = 1")
    with pytest.raises(ToolError, match="Could not find oldString"):
        tool("fs.edit", path="d.py", old_string="y = 0", new_string="y = 1")
    out = tool("fs.edit", path="d.py", old_string="x = 0", new_string="x = 1", replace_all=True)
    assert out["replacements"] == 2 and (ws / "d.py").read_text() == "x = 1\nx = 1\n"


def test_edit_empty_old_creates_file_only_when_absent(ws, tool):
    tool("fs.edit", path="fresh.md", old_string="", new_string="# Title\n")
    assert (ws / "fresh.md").read_text() == "# Title\n"
    with pytest.raises(ToolError, match="cannot be empty"):
        tool("fs.edit", path="fresh.md", old_string="", new_string="other")
    with pytest.raises(ToolError, match="identical"):
        tool("fs.edit", path="fresh.md", old_string="a", new_string="a")
    with pytest.raises(ToolError, match="not found"):
        tool("fs.edit", path="missing.py", old_string="a", new_string="b")


def test_edit_refuses_after_external_change_to_a_read_file(ws, tool):
    (ws / "s.py").write_text("v = 1\n")
    tool("fs.read", path="s.py")
    (ws / "s.py").write_text("v = 1\nw = 2\n")
    with pytest.raises(ToolError, match="modified since it was last read"):
        tool("fs.edit", path="s.py", old_string="v = 1", new_string="v = 3")


def test_edit_attaches_diagnostics(ws, tmp_path, ctx):
    files = FileTools(ws, scratch=ScratchSpace(tmp_path / "s2"))   # the real diagnostics function
    edit = {s.name: s for s in files.specs()}["fs.edit"]
    (ws / "ok.py").write_text("def f():\n    return 1\n")
    out = edit.handler(ctx, {"path": "ok.py", "old_string": "return 1", "new_string": "return (1"})
    d = out["diagnostics"]
    assert d["method"] in ("python compile",) or d["method"].startswith("lsp:")
    assert d["error_count"] >= 1 and "error(s) reported" in out["output"]
