"""The computer.* tool specs against the dry-run desktop: schemas, tiers and observations."""
from __future__ import annotations

import base64
import io

import jsonschema
import pytest
from PIL import Image

from ff.devices.desktop import DesktopActor, Element, specs
from ff.devices.desktop.dryrun import DryRunBackend
from ff.tools.spec import NeedsApproval, ToolContext, ToolError, ToolSpec

EXPECTED = {
    "computer.screenshot": "T0", "computer.zoom": "T0", "computer.cursor": "T0",
    "computer.elements": "T0", "computer.click": "T1", "computer.drag": "T1",
    "computer.move": "T1", "computer.scroll": "T1", "computer.type": "T1", "computer.key": "T1",
    "computer.hold_key": "T1", "computer.wait": "T0", "computer.open_app": "T1",
}


def ctx(**kw) -> ToolContext:
    return ToolContext(run_id="r", task_id="t", agent="computer", **kw)


@pytest.fixture
def actor():
    a = DesktopActor.dry_run((1920, 1080))
    yield a
    a.close()


@pytest.fixture
def tools(actor):
    return {s.name: s for s in specs(actor)}


def call(spec: ToolSpec, args: dict, **kw):
    jsonschema.validate(args, spec.input_schema)
    return spec.handler(ctx(**kw), args)


def test_every_tool_is_present_with_its_tier(tools):
    assert {n: s.tier for n, s in tools.items()} == EXPECTED
    for spec in tools.values():
        assert spec.group == "computer"
        assert spec.resource_ids({}) == ("desktop:0",)
        assert spec.description
        assert spec.hints.read_only == (spec.tier == "T0")


def test_schemas_are_valid_and_closed(tools):
    for spec in tools.values():
        jsonschema.Draft202012Validator.check_schema(spec.input_schema)
        assert spec.input_schema["type"] == "object"
        assert spec.input_schema["additionalProperties"] is False


@pytest.mark.parametrize(
    "name, args",
    [
        ("computer.click", {"coordinate": [1, 2], "extra": 1}),
        ("computer.click", {"coordinate": [1]}),
        ("computer.click", {"coordinate": [1, -2]}),
        ("computer.click", {"mark": 0}),
        ("computer.click", {"coordinate": [1, 2], "count": 4}),
        ("computer.click", {"coordinate": [1, 2], "button": "back"}),
        ("computer.scroll", {"direction": "down", "amount": 21}),
        ("computer.scroll", {"amount": 2}),
        ("computer.type", {"text": ""}),
        ("computer.type", {"text": "x" * 2001}),
        ("computer.key", {"keys": "a", "repeat": 101}),
        ("computer.hold_key", {"key": "shift", "seconds": 11}),
        ("computer.hold_key", {"key": "shift", "seconds": 0}),
        ("computer.wait", {"seconds": 31}),
        ("computer.zoom", {"region": [0, 0, 10]}),
        ("computer.open_app", {"name": "/usr/bin/xterm"}),
        ("computer.open_app", {"name": "xterm; rm -rf ~"}),
    ],
)
def test_schemas_refuse_bad_arguments(tools, name, args):
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(args, tools[name].input_schema)


def test_screenshot_is_scaled_to_the_model_size(tools):
    obs = call(tools["computer.screenshot"], {})
    assert (obs["width"], obs["height"]) == (1366, 768)
    assert obs["screen"] == [1920, 1080]
    assert obs["scale"] == pytest.approx(1366 / 1920)
    assert obs["mode"] == "dry_run" and obs["paused"] is False
    img = Image.open(io.BytesIO(base64.b64decode(obs["image_png_b64"])))
    assert img.size == (1366, 768) and img.format == "PNG"


def test_click_converts_model_coordinates_to_screen(actor, tools):
    obs = call(tools["computer.click"], {"coordinate": [683, 384], "count": 2, "modifiers": ["cmd"]})
    last = actor.backend.actions[-1]
    assert last == {**last, "kind": "click", "x": 960, "y": 540, "count": 2, "modifiers": "super"}
    assert obs["cursor"] == [683, 384]
    assert "double-click" in obs["action"]


def test_click_needs_exactly_one_target(tools):
    with pytest.raises(ToolError, match="exactly one"):
        call(tools["computer.click"], {})
    with pytest.raises(ToolError, match="exactly one"):
        call(tools["computer.click"], {"coordinate": [1, 1], "mark": 1})


def test_click_off_screen_names_the_range(tools):
    with pytest.raises(ToolError, match="0-1365"):
        call(tools["computer.click"], {"coordinate": [1400, 10]})


def test_every_action_reaches_the_backend(actor, tools):
    call(tools["computer.move"], {"coordinate": [10, 10]})
    call(tools["computer.drag"], {"start": [10, 10], "end": [500, 300]})
    call(tools["computer.scroll"], {"direction": "up", "amount": 4})
    call(tools["computer.type"], {"text": "namaste"})
    call(tools["computer.key"], {"keys": "ctrl+s", "repeat": 2})
    call(tools["computer.hold_key"], {"key": "shift", "seconds": 0.01})
    kinds = [a["kind"] for a in actor.backend.actions]
    assert kinds == ["move", "drag", "scroll", "type", "key", "hold_key"]
    drag = actor.backend.actions[1]
    assert drag["start"] == (14, 14) and drag["end"] == (703, 422) and drag["points"] > 2
    scroll = actor.backend.actions[2]
    assert (scroll["x"], scroll["y"]) == (703, 422)  # scrolled where the drag left the pointer
    assert actor.backend.actions[4]["keys"] == "ctrl+s" and actor.backend.actions[4]["repeat"] == 2


def test_cursor_zoom_wait_and_elements(tools):
    call(tools["computer.move"], {"coordinate": [100, 50]})
    assert call(tools["computer.cursor"], {})["cursor"] == [100, 50]
    zoomed = call(tools["computer.zoom"], {"region": [0, 0, 100, 50]})
    assert zoomed["width"] <= 1366 and zoomed["height"] <= 768
    assert zoomed["magnification"] > 1
    assert call(tools["computer.wait"], {"seconds": 0})["action"].startswith("waited")
    listed = call(tools["computer.elements"], {})
    assert listed["marks"] == [] and listed["total"] == 0 and "no accessibility tree" in listed["note"]


def test_marks_come_back_with_model_bboxes_and_can_be_clicked():
    elements = [
        Element("button", "Save", (200, 200, 100, 40)),
        Element("textbox", "Name", (200, 100, 400, 40), frozenset({"focused"})),
    ]
    actor = DesktopActor.dry_run((1920, 1080), elements=elements)
    try:
        tools = {s.name: s for s in specs(actor)}
        obs = call(tools["computer.screenshot"], {})
        assert [m["name"] for m in obs["marks"]] == ["Name", "Save"]
        save = obs["marks"][1]
        assert save["id"] == 2 and save["bbox"] == [142, 142, 71, 28]
        call(tools["computer.click"], {"mark": 2})
        click = actor.backend.actions[-1]
        assert (click["x"], click["y"]) == (250, 220)
        with pytest.raises(ToolError, match="no mark 9"):
            call(tools["computer.click"], {"mark": 9})
        found = call(tools["computer.elements"], {"query": "save"})
        assert [m["name"] for m in found["marks"]] == ["Save"] and found["total"] == 2
    finally:
        actor.close()


def test_open_app_asks_unless_allowed():
    actor = DesktopActor.dry_run(allowed_apps=["gedit"])
    try:
        tools = {s.name: s for s in specs(actor)}
        call(tools["computer.open_app"], {"name": "gedit"})
        with pytest.raises(NeedsApproval, match="Open firefox"):
            call(tools["computer.open_app"], {"name": "firefox"})
        obs = call(tools["computer.open_app"], {"name": "firefox"}, approved=True)
        assert obs["active_window"]["title"] == "firefox"
        assert actor.backend.opened == ["gedit", "firefox"]
    finally:
        actor.close()


def test_events_carry_no_typed_text(tools):
    seen = []
    c = ctx(emit=lambda kind, data: seen.append((kind, data)))
    tools["computer.type"].handler(c, {"text": "secret words"})
    assert seen == [("desktop.action", {"action": "type", "resource": "desktop:0", "mode": "dry_run", "chars": 12})]


def test_dry_run_backend_draws_its_log():
    backend = DryRunBackend((640, 480))
    backend.click(10, 10)
    img = backend.screenshot()
    assert img.size == (640, 480)
    # The header bar and the log text make the picture non-uniform.
    assert len(set(img.getdata())) > 2


def test_modes_are_explicit():
    with pytest.raises(ValueError, match="drive_enabled"):
        DesktopActor(DryRunBackend(), mode="drive")
    with pytest.raises(ValueError, match="Drive mode is off"):
        DesktopActor.drive(enable=False)
    with pytest.raises(ValueError, match="mode must be"):
        DesktopActor(DryRunBackend(), mode="live")  # type: ignore[arg-type]


def test_missing_x_programs_are_named():
    from ff.devices.desktop.backend import BackendError
    from ff.devices.desktop.x11 import X11Backend

    backend = X11Backend(":0", xdotool="ff-no-such-xdotool")
    with pytest.raises(BackendError, match="ff-no-such-xdotool is not installed"):
        backend.cursor()
    with pytest.raises(ValueError):
        X11Backend("not a display; rm")
