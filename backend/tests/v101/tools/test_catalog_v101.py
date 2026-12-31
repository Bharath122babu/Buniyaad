"""The v1.01 catalogue: every built tool is named in TOOL_GROUPS (and the reverse), schemas are valid JSON
Schema, tiers follow the plan, there is no T3, and the v5 names match the real v5 tool factories."""
from __future__ import annotations

import tempfile
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator

from ff.tools.catalog_v101 import (
    READ_ONLY,
    TOOL_GROUPS,
    V5_GROUPS,
    V101_TOOLS,
    V101Tools,
    build_v101_tools,
    group_of,
    search_adapter,
)
from ff.tools.phone import Notifier

from .test_comms_tools import FakePort


@pytest.fixture
def v101(ws):
    tools = V101Tools(root=ws, comms=FakePort(), agent_names=["Verifier"], notifier=Notifier(None))
    yield tools
    tools.close()


def test_every_built_tool_is_catalogued(v101):
    names = [s.name for s in v101.specs()]
    assert len(names) == len(set(names)), "duplicate tool names"
    assert set(names) == V101_TOOLS
    for spec in v101.specs():
        assert spec.name in TOOL_GROUPS[group_of(spec.name)]


def test_schemas_are_valid_and_closed(v101):
    for spec in v101.specs():
        Draft202012Validator.check_schema(spec.input_schema)
        assert spec.input_schema["type"] == "object" and spec.input_schema.get("additionalProperties") is False, spec.name
        assert spec.description and len(spec.description) < 800, spec.name


def test_tiers(v101):
    tiers = {s.name: s.tier for s in v101.specs()}
    assert set(tiers.values()) <= {"T0", "T1", "T2"}
    assert {n for n, t in tiers.items() if t == "T2"} == {"git.push", "git.open_pr", "deploy.docker_build",
                                                          "deploy.compose_up", "deploy.compose_down"}
    for group, names in READ_ONLY.items():
        assert all(tiers.get(n, "T0") == "T0" for n in names), group   # editor.diagnostics is v5's (T0)
    for spec in v101.specs():
        if spec.tier == "T0":
            assert spec.hints.read_only, spec.name


def test_no_tool_types_secrets_or_pays(v101):
    banned = ("password", "otp", "pay", "sign", "aadhaar", "pan_number", "card", "accept_terms")
    for spec in v101.specs():
        props = " ".join(spec.input_schema.get("properties", {}))
        assert not any(b in spec.name or b in props for b in banned), spec.name


def test_v5_names_match_the_real_factories():
    from ff.devices.browser.tools import specs as browser_specs
    from ff.devices.desktop.tools import specs as desktop_specs
    from ff.devices.editor import Editor
    from ff.devices.terminal import SessionManager
    from ff.tools.fs import FileTools
    from ff.tools.web import tools as web_tools
    root = tempfile.mkdtemp()
    files = FileTools(root, diagnose=None)
    real = {
        "browser": [s.name for s in browser_specs(SimpleNamespace(resource="browser:default", profile="default"))],
        "computer": [s.name for s in desktop_specs(SimpleNamespace(resource="desktop:0"))],
        "terminal": [s.name for s in SessionManager(root).specs()],
        "editor": [s.name for s in Editor(root, files.state).specs()],
        "files": [s.name for s in files.specs()] + ["code.diff"],
        "web": [s.name for s in web_tools.specs(SimpleNamespace(name="x", search=lambda *a: []))],
    }
    for group, names in real.items():
        assert sorted(V5_GROUPS[group]) == sorted(names), group


def test_without_workspace_or_comms(monkeypatch):
    monkeypatch.delenv("FF_NOTIFY_TELEGRAM_TOKEN", raising=False)
    monkeypatch.delenv("FF_NOTIFY_WEBHOOK_URL", raising=False)
    tools = V101Tools(env={})
    assert [s.name for s in tools.specs()] == ["phone.notify"]
    assert tools.availability()["phone.notify"]()[0] is False


def test_availability_and_builder(ws, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name, *a, **k: None)
    tools = V101Tools(root=ws, notifier=Notifier(None), env={})
    available = tools.availability()
    assert available["git.status"]() == (False, "git is not installed")
    assert available["deploy.docker_build"]()[0] is False
    assert "deploy.health_check" not in available
    tools.close()
    assert {s.name for s in build_v101_tools(root=ws, notifier=Notifier(None), env={})} == V101_TOOLS - {
        "comms.send_message", "comms.drop_report", "comms.ask_founder", "comms.update_goal"}


def test_search_adapter_is_cached():
    from ff.tools.web.cache import CachedSearch
    assert isinstance(search_adapter({}), CachedSearch)
    assert search_adapter({"FF_WEB_SEARCH_PROVIDER": "off"}) is None
