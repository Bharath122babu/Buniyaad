"""The Codex apply_patch format: parsing, fuzzy context, add/delete/update/move, atomicity, confinement."""
from __future__ import annotations

import os

import pytest

from ff.tools.fs import patch as patch_module
from ff.tools.fs.patch_format import (
    AddFile,
    Chunk,
    DeleteFile,
    PatchError,
    UpdateFile,
    apply_chunks,
    parse_patch,
)
from ff.tools.fs.seek import seek_sequence
from ff.tools.spec import ToolError

# -- parser (cases from Codex's parser tests) -----------------------------------------------------------

def test_parse_rejects_missing_markers():
    with pytest.raises(PatchError, match="first line of the patch must be"):
        parse_patch("bad")
    with pytest.raises(PatchError, match="last line of the patch must be"):
        parse_patch("*** Begin Patch\nbad")


def test_parse_all_hunk_kinds():
    hunks = parse_patch(
        "*** Begin Patch\n"
        "*** Add File: path/add.py\n+abc\n+def\n"
        "*** Delete File: path/delete.py\n"
        "*** Update File: path/update.py\n*** Move to: path/update2.py\n"
        "@@ def f():\n-    pass\n+    return 123\n"
        "*** End Patch")
    assert hunks == [
        AddFile("path/add.py", "abc\ndef\n"),
        DeleteFile("path/delete.py"),
        UpdateFile("path/update.py", "path/update2.py",
                   [Chunk("def f():", ["    pass"], ["    return 123"], [], False)]),
    ]


def test_parse_first_chunk_without_header_and_context_indices():
    hunks = parse_patch("*** Begin Patch\n*** Update File: file2.py\n import foo\n+bar\n*** End Patch")
    assert hunks == [UpdateFile("file2.py", None, [Chunk(None, ["import foo"], ["import foo", "bar"], [(0, 0)])])]


def test_parse_errors_name_the_line():
    with pytest.raises(PatchError, match="Update file hunk for path 'test.py' is empty"):
        parse_patch("*** Begin Patch\n*** Update File: test.py\n*** End Patch")
    with pytest.raises(PatchError, match="line 3, Unexpected line found in update hunk: 'garbage'"):
        parse_patch("*** Begin Patch\n*** Update File: a.py\ngarbage\n*** End Patch")
    with pytest.raises(PatchError, match="is not a valid hunk header"):
        parse_patch("*** Begin Patch\n*** Frobnicate File: x\n*** End Patch")


def test_parse_lenient_heredoc_and_whitespace():
    hunks = parse_patch("<<'EOF'\n*** Begin Patch \n*** Add File: foo\n+hi\n *** End Patch\nEOF\n")
    assert hunks == [AddFile("foo", "hi\n")]


def test_parse_end_of_file_marker():
    hunks = parse_patch("*** Begin Patch\n*** Update File: a\n@@\n-x\n+y\n*** End of File\n*** End Patch")
    assert hunks[0].chunks[0].is_end_of_file


# -- seek_sequence -------------------------------------------------------------------------------------

def test_seek_sequence_passes():
    assert seek_sequence(["foo", "bar", "baz"], ["bar", "baz"], 0, False) == 1
    assert seek_sequence(["foo   ", "bar\t\t"], ["foo", "bar"], 0, False) == 0
    assert seek_sequence(["    foo   ", "   bar\t"], ["foo", "bar"], 0, False) == 0
    assert seek_sequence(["x = \u201cquoted\u201d \u2014 dash"], ['x = "quoted" - dash'], 0, False) == 0
    assert seek_sequence(["just one line"], ["too", "many", "lines"], 0, False) is None
    assert seek_sequence(["a", "b", "a", "b"], ["a", "b"], 0, True) == 2


def test_apply_chunks_keeps_original_context_lines():
    text = "def f():\n    x = 1   \n    return x\n"
    chunk = Chunk(None, ["def f():", "    x = 1", "    return x"], ["def f():", "    x = 1", "    return x + 1"],
                  [(0, 0), (1, 1)])
    # the fuzzy-matched context line keeps its trailing spaces
    assert apply_chunks(text, "f.py", [chunk]) == "def f():\n    x = 1   \n    return x + 1\n"


def test_apply_chunks_crlf_file():
    out = apply_chunks("a\r\nb\r\nc\r\n", "f", [Chunk(None, ["b"], ["B", "B2"], [])])
    assert out == "a\r\nB\r\nB2\r\nc\r\n"


def test_pure_addition_with_context_inserts_after_it():
    text = "class A:\n    def one(self):\n        pass\nx = 1\n"
    out = apply_chunks(text, "a.py", [Chunk("class A:", [], ["    def zero(self):", "        pass"], [])])
    assert out.startswith("class A:\n    def zero(self):\n        pass\n    def one(self):")
    assert apply_chunks("a\n", "f", [Chunk(None, [], ["b"], [])]) == "a\nb\n"


def test_missing_context_reports_lines():
    with pytest.raises(PatchError, match="Failed to find expected lines in f"):
        apply_chunks("a\nb\n", "f", [Chunk(None, ["zzz"], ["y"], [])])
    with pytest.raises(PatchError, match="Failed to find context 'nope'"):
        apply_chunks("a\n", "f", [Chunk("nope", ["a"], ["b"], [])])


# -- the tool ------------------------------------------------------------------------------------------

def test_apply_patch_add_delete_update_move(ws, tool):
    (ws / "old.py").write_text("print('bye')\n")
    (ws / "mod.py").write_text("def f():\n    pass\n\ndef g():\n    return 0\n")
    (ws / "mv.py").write_text("A = 1\n")
    out = tool("fs.apply_patch", patch=(
        "*** Begin Patch\n"
        "*** Add File: pkg/new.py\n+VALUE = 42\n"
        "*** Delete File: old.py\n"
        "*** Update File: mod.py\n@@ def g():\n-    return 0\n+    return 1\n"
        "*** Update File: mv.py\n*** Move to: moved/mv2.py\n-A = 1\n+A = 2\n"
        "*** End Patch"))
    assert (ws / "pkg/new.py").read_text() == "VALUE = 42\n"
    assert not (ws / "old.py").exists() and not (ws / "mv.py").exists()
    assert (ws / "mod.py").read_text() == "def f():\n    pass\n\ndef g():\n    return 1\n"
    assert (ws / "moved/mv2.py").read_text() == "A = 2\n"
    assert sorted(out["added"]) == ["moved/mv2.py", "pkg/new.py"]
    assert sorted(out["deleted"]) == ["mv.py", "old.py"] and out["modified"] == ["mod.py"]
    assert "R mv.py -> moved/mv2.py" in out["output"]


def test_apply_patch_fuzzy_context(ws, tool):
    (ws / "f.py").write_text("def run():   \n    step_one()\n    step_two()\n")
    tool("fs.apply_patch", patch="*** Begin Patch\n*** Update File: f.py\n@@\n def run():\n-  step_one()\n+  step_1()\n"
                                 "     step_two()\n*** End Patch")
    assert (ws / "f.py").read_text() == "def run():   \n  step_1()\n    step_two()\n"


def test_apply_patch_compute_failure_changes_nothing(ws, tool):
    (ws / "a.py").write_text("a = 1\n")
    (ws / "b.py").write_text("b = 1\n")
    with pytest.raises(ToolError, match="Failed to find expected lines in b.py"):
        tool("fs.apply_patch", patch="*** Begin Patch\n*** Update File: a.py\n-a = 1\n+a = 2\n"
                                     "*** Add File: c.py\n+c\n"
                                     "*** Update File: b.py\n-nope\n+b = 2\n*** End Patch")
    assert (ws / "a.py").read_text() == "a = 1\n" and (ws / "b.py").read_text() == "b = 1\n"
    assert not (ws / "c.py").exists()


def test_apply_patch_commit_failure_rolls_back(ws, tool, monkeypatch):
    (ws / "a.py").write_text("a = 1\n")
    (ws / "b.py").write_text("b = 1\n")
    real = patch_module.atomic_write
    calls = []

    def flaky(path, data):
        calls.append(path.name)
        if len(calls) == 3:   # a.py and new/c.py written, then the third write fails
            raise OSError("disk full")
        real(path, data)

    monkeypatch.setattr(patch_module, "atomic_write", flaky)
    with pytest.raises(ToolError, match="every file was restored"):
        tool("fs.apply_patch", patch="*** Begin Patch\n*** Update File: a.py\n-a = 1\n+a = 2\n"
                                     "*** Add File: new/c.py\n+c\n"
                                     "*** Update File: b.py\n-b = 1\n+b = 2\n*** End Patch")
    assert (ws / "a.py").read_text() == "a = 1\n" and (ws / "b.py").read_text() == "b = 1\n"
    assert not (ws / "new").exists()


def test_apply_patch_rejects_paths_outside_workspace(ws, tool, tmp_path):
    for path in ("../escape.py", str(tmp_path / "abs.py"), ".env", ".git/hooks/pre-commit"):
        with pytest.raises(ToolError):
            tool("fs.apply_patch", patch=f"*** Begin Patch\n*** Add File: {path}\n+x\n*** End Patch")
    (ws / "in.py").write_text("x\n")
    with pytest.raises(ToolError):
        tool("fs.apply_patch", patch="*** Begin Patch\n*** Update File: in.py\n*** Move to: ../out.py\n-x\n+y\n"
                                     "*** End Patch")
    assert (ws / "in.py").read_text() == "x\n" and not (tmp_path / "escape.py").exists()


def test_apply_patch_refuses_add_over_existing_and_missing_delete(ws, tool):
    (ws / "here.py").write_text("x\n")
    with pytest.raises(ToolError, match="already exists"):
        tool("fs.apply_patch", patch="*** Begin Patch\n*** Add File: here.py\n+y\n*** End Patch")
    with pytest.raises(ToolError, match="no such file"):
        tool("fs.apply_patch", patch="*** Begin Patch\n*** Delete File: gone.py\n*** End Patch")


def test_apply_patch_sequential_hunks_on_one_file(ws, tool):
    (ws / "s.py").write_text("one\ntwo\n")
    tool("fs.apply_patch", patch="*** Begin Patch\n*** Update File: s.py\n-one\n+ONE\n"
                                 "*** Update File: s.py\n-two\n+TWO\n*** End Patch")
    assert (ws / "s.py").read_text() == "ONE\nTWO\n"


def test_apply_patch_preserves_bom_and_crlf(ws, tool):
    (ws / "w.txt").write_bytes(b"\xef\xbb\xbfa\r\nb\r\n")
    tool("fs.apply_patch", patch="*** Begin Patch\n*** Update File: w.txt\n a\n-b\n+c\n*** End Patch")
    assert (ws / "w.txt").read_bytes() == b"\xef\xbb\xbfa\r\nc\r\n"


def test_apply_patch_resources_and_stale_read(ws, tool, files):
    spec = {s.name: s for s in files.specs()}["fs.apply_patch"]
    assert spec.resource_ids({"patch": "*** Begin Patch\n*** Update File: b.py\n*** Move to: a.py\n-x\n+y\n"
                                       "*** End Patch"}) == ("file:a.py", "file:b.py")
    assert spec.resource_ids({"patch": "not a patch"}) == ()
    (ws / "r.py").write_text("x\n")
    tool("fs.read", path="r.py")
    (ws / "r.py").write_text("x\ny\n")
    with pytest.raises(ToolError, match="modified since it was last read"):
        tool("fs.apply_patch", patch="*** Begin Patch\n*** Update File: r.py\n-x\n+z\n*** End Patch")


def test_apply_patch_symlink_target_refused(ws, tool, tmp_path):
    (tmp_path / "real.py").write_text("x\n")
    os.symlink(tmp_path / "real.py", ws / "ln.py")
    with pytest.raises(ToolError, match="Symlinks"):
        tool("fs.apply_patch", patch="*** Begin Patch\n*** Update File: ln.py\n-x\n+y\n*** End Patch")
    assert (tmp_path / "real.py").read_text() == "x\n"
