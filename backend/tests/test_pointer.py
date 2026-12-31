import pytest

from ff.state import pointer


def test_parse_and_escape_round_trip():
    tokens = ["a/b", "c~d", "0"]
    assert pointer.parse(pointer.join(tokens)) == tokens
    assert pointer.join(tokens) == "/a~1b/c~0d/0"


def test_parse_rejects_relative():
    with pytest.raises(pointer.PointerError):
        pointer.parse("a/b")


def test_get_and_exists():
    doc = {"a": [{"b": 1}]}
    assert pointer.get(doc, "/a/0/b") == 1
    assert not pointer.exists(doc, "/a/1/b")
    assert not pointer.exists(doc, "/a/x")


def test_match_covers_and_structural_prefix():
    assert pointer.match("/p/*/price", "/p/3/price")
    assert not pointer.match("/p/*/price", "/p/3/price/value")
    assert pointer.covers("/p/*/price", "/p/3/price/value")
    assert not pointer.covers("/p/*/price", "/p/3")
    assert pointer.is_structural_prefix("/p/3", "/p/*/price")
    assert not pointer.is_structural_prefix("/q", "/p/*/price")


def test_expand_keeps_absent_leaves_and_skips_absent_containers():
    doc = {"p": [{"price": 1}, {}]}
    assert pointer.expand(doc, "/p/*/price") == ["/p/0/price", "/p/1/price"]
    assert pointer.expand({"p": []}, "/p/*/price") == []
    assert pointer.expand({}, "/x/y") == ["/x/y"]


def test_diff_paths_reports_changes_additions_removals_and_type_changes():
    before = {"a": 1, "b": [1, 2], "c": {"d": True}, "e": []}
    after = {"a": 2, "b": [1], "c": {"d": 1}, "e": [5]}
    assert pointer.diff_paths(before, after) == {"/a", "/b/1", "/c/d", "/e", "/e/0"}
    assert pointer.diff_paths(before, before) == set()
