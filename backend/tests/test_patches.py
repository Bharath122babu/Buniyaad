import copy

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ff.state import patches


def ops(*raw):
    return patches.parse_ops(list(raw))


def test_replace_add_remove_on_objects_and_inverse():
    doc = {"a": 1, "b": {"c": 2}}
    new, inv = patches.apply(doc, ops(
        {"op": "replace", "path": "/a", "value": 5},
        {"op": "add", "path": "/b/d", "value": 3},
        {"op": "remove", "path": "/b/c"},
    ))
    assert new == {"a": 5, "b": {"d": 3}}
    assert doc == {"a": 1, "b": {"c": 2}}, "input must not be mutated"
    back, _ = patches.apply(new, inv)
    assert back == doc


def test_array_insert_append_and_remove():
    doc = {"xs": [1, 2]}
    new, inv = patches.apply(doc, ops(
        {"op": "add", "path": "/xs/0", "value": 0},
        {"op": "add", "path": "/xs/-", "value": 3},
        {"op": "remove", "path": "/xs/1"},
    ))
    assert new == {"xs": [0, 2, 3]}
    assert patches.apply(new, inv)[0] == doc


def test_add_over_existing_key_inverts_to_replace():
    doc = {"a": 1}
    new, inv = patches.apply(doc, ops({"op": "add", "path": "/a", "value": 2}))
    assert new == {"a": 2}
    assert patches.apply(new, inv)[0] == doc


def test_test_op_guards_the_patch():
    with pytest.raises(patches.PatchError):
        patches.apply({"a": 1}, ops({"op": "test", "path": "/a", "value": 2}))
    assert patches.apply({"a": 1}, ops({"op": "test", "path": "/a", "value": 1}))[0] == {"a": 1}


@pytest.mark.parametrize("path", ["/derived/x", "/derived", "/version", "/business_id", "/schema_version", ""])
def test_forbidden_paths(path):
    with pytest.raises(patches.PatchError):
        patches.apply({"derived": {}}, ops({"op": "add", "path": path, "value": 1}))


@pytest.mark.parametrize("raw", [
    {"op": "remove", "path": "/missing"},
    {"op": "replace", "path": "/missing", "value": 1},
    {"op": "add", "path": "/no/parent", "value": 1},
    {"op": "add", "path": "/xs/5", "value": 1},
    {"op": "add", "path": "/xs/01", "value": 1},
])
def test_errors_on_bad_paths(raw):
    with pytest.raises(patches.PatchError):
        patches.apply({"xs": [1]}, ops(raw))


def test_value_required_and_unknown_ops_rejected():
    with pytest.raises(ValueError):
        patches.parse_ops([{"op": "replace", "path": "/a"}])
    with pytest.raises(ValueError):
        patches.parse_ops([{"op": "move", "path": "/a", "from": "/b"}])
    with pytest.raises(patches.PatchError):
        patches.parse_ops([])


scalars = st.one_of(st.integers(-5, 5), st.text(max_size=3), st.booleans(), st.none())


@st.composite
def doc_and_ops(draw):
    doc = {"k": draw(st.dictionaries(st.sampled_from("abcd"), scalars, max_size=4)),
           "xs": draw(st.lists(scalars, max_size=4))}
    work = copy.deepcopy(doc)
    raw = []
    for _ in range(draw(st.integers(1, 6))):
        target = draw(st.sampled_from(["k", "xs"]))
        if target == "k":
            key = draw(st.sampled_from("abcd"))
            if key in work["k"] and draw(st.booleans()):
                raw.append({"op": "remove", "path": f"/k/{key}"})
                del work["k"][key]
            else:
                v = draw(scalars)
                raw.append({"op": "add", "path": f"/k/{key}", "value": v})
                work["k"][key] = v
        else:
            n = len(work["xs"])
            choice = draw(st.integers(0, 2))
            if choice == 0 or n == 0:
                v = draw(scalars)
                idx = draw(st.integers(0, n))
                raw.append({"op": "add", "path": f"/xs/{idx}", "value": v})
                work["xs"].insert(idx, v)
            elif choice == 1:
                idx = draw(st.integers(0, n - 1))
                raw.append({"op": "remove", "path": f"/xs/{idx}"})
                del work["xs"][idx]
            else:
                idx = draw(st.integers(0, n - 1))
                v = draw(scalars)
                raw.append({"op": "replace", "path": f"/xs/{idx}", "value": v})
                work["xs"][idx] = v
    return doc, raw, work


@settings(max_examples=300, deadline=None)
@given(doc_and_ops())
def test_inverse_restores_any_patch(case):
    doc, raw, expected = case
    new, inv = patches.apply(doc, patches.parse_ops(raw))
    assert new == expected
    assert patches.apply(new, inv)[0] == doc
