"""Helpers shared by the browser device tests."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from ff.devices.browser.node_backend import find_jsdom, find_node

FIXTURES = Path(__file__).with_name("fixtures")
BASE = "https://fixtures.test/"

needs_node = pytest.mark.skipif(not (find_node() and find_jsdom()), reason="node and jsdom are needed")


def url(name: str) -> str:
    return BASE + name


def element(state: dict[str, Any], name: str) -> dict[str, Any]:
    """The indexed element called ``name`` (from a raw index result)."""
    for e in state["elements"]:
        if e["name"] == name:
            return e
    raise AssertionError(f"no element named {name!r} in {[e['name'] for e in state['elements']]}")


def ref_of(obs: dict[str, Any], name: str) -> str:
    """The ref of the element called ``name`` in an observation's state text."""
    for line in obs["state_text"].splitlines():
        if f'"{name}"' in line and "[ref=" in line:
            return line.split("[ref=")[1].split("]")[0]
    raise AssertionError(f"no {name!r} in:\n{obs['state_text']}")
