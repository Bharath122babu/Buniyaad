"""Coordinate scaling between the real screen and the model's screenshot, and the key grammar."""
from __future__ import annotations

import pytest

from ff.devices.desktop.backend import parse_combo, parse_keys
from ff.devices.desktop.scaling import Scaler, choose_target
from ff.tools.spec import ToolError


@pytest.mark.parametrize(
    "screen, expected",
    [
        ((1024, 768), None),            # already XGA: not smaller than the target, keep it
        ((1280, 800), None),            # already WXGA
        ((1366, 768), None),            # already FWXGA
        ((1600, 1200), ("XGA", 1024, 768)),
        ((2048, 1536), ("XGA", 1024, 768)),
        ((1440, 900), ("WXGA", 1280, 800)),
        ((2560, 1600), ("WXGA", 1280, 800)),
        ((1920, 1080), ("FWXGA", 1366, 768)),
        ((3840, 2160), ("FWXGA", 1366, 768)),
        ((2560, 1080), None),           # 21:9 matches no target
        ((1080, 1920), None),           # portrait matches no target
        ((800, 600), None),             # 4:3 but smaller than XGA
    ],
)
def test_choose_target(screen, expected):
    assert choose_target(*screen) == expected


def test_choose_target_rejects_empty_screen():
    with pytest.raises(ValueError):
        choose_target(0, 800)


@pytest.mark.parametrize(
    "screen, model_point, screen_point",
    [
        ((1920, 1080), (0, 0), (0, 0)),
        ((1920, 1080), (683, 384), (960, 540)),
        ((1920, 1080), (1365, 767), (1919, 1079)),
        ((2560, 1600), (640, 400), (1280, 800)),
        ((2560, 1600), (1279, 799), (2558, 1598)),
        ((1600, 1200), (512, 384), (800, 600)),
        ((1280, 800), (300, 200), (300, 200)),
    ],
)
def test_to_screen(screen, model_point, screen_point):
    scaler = Scaler.for_screen(*screen)
    assert scaler.to_screen(model_point) == screen_point


@pytest.mark.parametrize("screen", [(1920, 1080), (2560, 1600), (1600, 1200), (1440, 900), (1280, 800)])
def test_round_trip_lands_on_the_same_model_pixel(screen):
    scaler = Scaler.for_screen(*screen)
    for x in range(0, scaler.model_width, 97):
        for y in range(0, scaler.model_height, 89):
            sx, sy = scaler.to_screen((x, y))
            assert 0 <= sx < screen[0] and 0 <= sy < screen[1]
            mx, my = scaler.to_model((sx, sy))
            assert abs(mx - x) <= 1 and abs(my - y) <= 1


def test_scale_and_sizes():
    scaler = Scaler.for_screen(2560, 1600)
    assert scaler.target == "WXGA"
    assert scaler.model_size == (1280, 800)
    assert scaler.scale == pytest.approx(0.5)
    plain = Scaler.for_screen(2560, 1600, enabled=False)
    assert plain.model_size == (2560, 1600) and plain.scale == 1.0


@pytest.mark.parametrize("point", [(1366, 10), (10, 768), (-1, 5), (5, -1)])
def test_out_of_bounds_names_the_valid_range(point):
    scaler = Scaler.for_screen(1920, 1080)
    with pytest.raises(ToolError) as err:
        scaler.to_screen(point)
    message = str(err.value)
    assert "0-1365" in message and "0-767" in message


@pytest.mark.parametrize("bad", [(1.5, 2), ("1", 2), (1,), (1, 2, 3), None, (True, 2)])
def test_malformed_points_are_refused(bad):
    with pytest.raises(ToolError):
        Scaler.for_screen(1920, 1080).to_screen(bad)


def test_to_model_clamps_to_picture():
    scaler = Scaler.for_screen(1920, 1080)
    assert scaler.to_model((1919, 1079)) == (1365, 767)
    assert scaler.to_model((5000, -20)) == (1365, 0)


def test_region_to_screen():
    scaler = Scaler.for_screen(2560, 1600)
    assert scaler.region_to_screen([0, 0, 640, 400]) == (0, 0, 1280, 800)
    assert scaler.region_to_screen([100, 50, 101, 51]) == (200, 100, 202, 102)
    with pytest.raises(ToolError):
        scaler.region_to_screen([10, 10, 10, 20])
    with pytest.raises(ToolError):
        scaler.region_to_screen([0, 0, 1281, 10])


def test_bbox_to_model():
    scaler = Scaler.for_screen(2560, 1600)
    assert scaler.bbox_to_model((200, 100, 50, 1)) == (100, 50, 25, 1)


# --- keys -----------------------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text, combos",
    [
        ("Return", [("enter",)]),
        ("ctrl+s", [("ctrl", "s")]),
        ("Shift+Ctrl+T", [("ctrl", "shift", "t")]),
        ("cmd+q", [("super", "q")]),
        ("alt+F4", [("alt", "f4")]),
        ("ctrl+a Delete", [("ctrl", "a"), ("delete",)]),
        ("ctrl+plus", [("ctrl", "+")]),
        ("Page_Down esc", [("pagedown",), ("escape",)]),
        ("+", [("+",)]),
    ],
)
def test_parse_keys(text, combos):
    assert parse_keys(text) == combos


@pytest.mark.parametrize("bad", ["", "   ", "ctrl+", "ctrl++", "hyper+x", "ctrl+ctrl", "a+b", "é"])
def test_parse_keys_refuses(bad):
    with pytest.raises(ToolError):
        parse_keys(bad)


def test_parse_combo_orders_modifiers():
    assert parse_combo("super+alt+ctrl+x") == ("ctrl", "alt", "super", "x")
