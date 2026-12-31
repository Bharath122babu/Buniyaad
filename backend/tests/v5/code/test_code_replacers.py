"""The OpenCode replacer chain, one fixture per replacer, through replace()."""
from __future__ import annotations

import pytest

from ff.tools.fs.replacers import (
    CHAIN,
    DISPROPORTIONATE,
    MULTIPLE,
    NOT_FOUND,
    ReplaceError,
    block_anchor_replacer,
    context_aware_replacer,
    escape_normalized_replacer,
    indentation_flexible_replacer,
    levenshtein,
    line_trimmed_replacer,
    multi_occurrence_replacer,
    replace,
    trimmed_boundary_replacer,
    whitespace_normalized_replacer,
)


def test_chain_order_matches_opencode():
    assert [name for name, _ in CHAIN] == [
        "simple", "line_trimmed", "block_anchor", "whitespace_normalized", "indentation_flexible",
        "escape_normalized", "trimmed_boundary", "context_aware", "multi_occurrence"]


def test_levenshtein():
    assert levenshtein("kitten", "sitting") == 3
    assert levenshtein("", "abc") == 3
    assert levenshtein("same", "same") == 0


def test_simple_exact_match():
    out, name, n = replace("a = 1\nb = 2\n", "b = 2", "b = 3")
    assert (out, name, n) == ("a = 1\nb = 3\n", "simple", 1)


def test_line_trimmed_tolerates_trailing_whitespace_and_indent_per_line():
    content = "def f():\n    x = 1   \n    return x\n"
    find = "x = 1\nreturn x"
    assert list(line_trimmed_replacer(content, find)) == ["    x = 1   \n    return x"]
    out, name, _ = replace(content, find, "    x = 2\n    return x")
    assert name == "line_trimmed" and out == "def f():\n    x = 2\n    return x\n"


def test_block_anchor_single_candidate_with_drifted_middle():
    content = "def compute(a, b):\n    total = a + b\n    total *= 2\n    return total\n"
    find = "def compute(a, b):\n    total = a + bb\n    total *= 3\n    return total"
    assert list(block_anchor_replacer(content, find)) == [content.rstrip("\n")]
    out, name, _ = replace(content, find, "def compute(a, b):\n    return (a + b) * 2")
    assert name == "block_anchor"
    assert out == "def compute(a, b):\n    return (a + b) * 2\n"


def test_block_anchor_needs_three_lines_and_rejects_dissimilar_middle():
    assert list(block_anchor_replacer("a\nb\n", "a\nb")) == []
    content = "start\ncompletely different words here\nend\n"
    assert list(block_anchor_replacer(content, "start\nxyz 123 qq\nend")) == []


def test_whitespace_normalized_inside_a_line():
    content = "value  =   compute( x,y )\n"
    assert "value  =   compute( x,y )" in list(whitespace_normalized_replacer(content, "value = compute( x,y )"))
    out, name, _ = replace(content, "value = compute( x,y )", "value = compute(x, y)")
    assert out == "value = compute(x, y)\n"
    assert name in ("line_trimmed", "whitespace_normalized")


def test_indentation_drift_is_matched_by_indentation_flexible():
    content = "class A:\n    def f(self):\n        if x:\n            return 1\n"
    find = "if x:\n    return 1"          # model forgot the class/method indentation
    assert list(indentation_flexible_replacer(content, find)) == ["        if x:\n            return 1"]
    out, _, _ = replace(content, find, "        if x:\n            return 2")
    assert out == "class A:\n    def f(self):\n        if x:\n            return 2\n"


def test_escape_normalized_replacer():
    content = 'print("a\\tb")\nmsg = "line1\nline2"\n'
    # The model double-escaped a real newline in the file as \n.
    find = 'msg = "line1\\nline2"'
    assert 'msg = "line1\nline2"' in list(escape_normalized_replacer(content, find))
    out, name, _ = replace(content, find, 'msg = "joined"')
    assert name == "escape_normalized"
    assert out == 'print("a\\tb")\nmsg = "joined"\n'


def test_trimmed_boundary_replacer():
    content = "alpha\nbeta\ngamma\n"
    assert list(trimmed_boundary_replacer(content, "\n\nbeta\n\n"))[:1] == ["beta"]
    assert list(trimmed_boundary_replacer(content, "beta")) == []


def test_context_aware_replacer_half_the_middle_matches():
    content = "def g():\n    a = 1\n    b = 2\n    c = 3\n    return a\n"
    find = "def g():\n    a = 1\n    b = 20\n    c = 3\n    return a"
    assert list(context_aware_replacer(content, find)) == [content.rstrip("\n")]


def test_multi_occurrence_and_replace_all():
    content = "x = 1\ny = x\nz = x\n"
    assert list(multi_occurrence_replacer(content, "x")) == ["x", "x", "x"]
    out, _, n = replace(content, "x", "w", replace_all=True)
    assert out == "w = 1\ny = w\nz = w\n" and n == 3


def test_multiple_matches_is_refused():
    with pytest.raises(ReplaceError, match="Found multiple matches"):
        replace("x = 1\nx = 1\n", "x = 1", "x = 2")
    assert MULTIPLE.startswith("Found multiple matches for oldString")


def test_not_found():
    with pytest.raises(ReplaceError) as e:
        replace("a\nb\n", "nothing like this", "z")
    assert str(e.value) == NOT_FOUND


def test_disproportionate_match_is_refused():
    middle = [f"    step({i})" for i in range(8)]
    find = "\n".join(["def run():", *middle, "    return done"])
    drifted = middle[:6] + ["    " + "x" * 2000, "    " + "y" * 2000]   # two lines replaced by huge ones
    content = "\n".join(["def run():", *drifted, "    return done"]) + "\n"
    assert list(block_anchor_replacer(content, find))   # the anchors and 6 of 8 middle lines match
    with pytest.raises(ReplaceError) as e:
        replace(content, find, "def run():\n    return done")
    assert str(e.value) == DISPROPORTIONATE


def test_identical_and_empty_old_are_refused():
    with pytest.raises(ReplaceError, match="identical"):
        replace("a", "a", "a")
    with pytest.raises(ReplaceError, match="cannot be empty"):
        replace("a", "", "b")
