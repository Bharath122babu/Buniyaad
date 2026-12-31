"""Set-of-marks: numbering, clipping, de-duplication, drawing and resolution."""
from __future__ import annotations

import pytest
from PIL import Image

from ff.devices.desktop.backend import Element
from ff.devices.desktop.marks import build_marks, draw_marks, element_at, filter_marks, resolve
from ff.devices.desktop.scaling import Scaler
from ff.tools.spec import ToolError

SCREEN = (1920, 1080)


def el(name, x, y, w=100, h=30, role="button"):
    return Element(role, name, (x, y, w, h))


def test_marks_are_numbered_in_reading_order():
    marks = build_marks([el("C", 500, 400), el("B", 600, 100), el("A", 100, 103), el("D", 50, 900)], SCREEN)
    assert [(m.id, m.name) for m in marks] == [(1, "A"), (2, "B"), (3, "C"), (4, "D")]


def test_offscreen_tiny_and_duplicate_elements_are_dropped_and_edges_clipped():
    marks = build_marks(
        [el("off", 3000, 10), el("tiny", 10, 10, 2, 2), el("dup", 10, 50), el("dup", 10, 50),
         el("edge", 1880, 1060, 100, 100)],
        SCREEN,
    )
    assert [m.name for m in marks] == ["dup", "edge"]
    assert marks[1].bbox == (1880, 1060, 40, 20)


def test_limit_caps_the_list():
    many = [el(f"b{i}", (i % 19) * 100, (i // 19) * 40) for i in range(400)]
    assert len(build_marks(many, SCREEN, limit=150)) == 150


def test_resolve_and_errors():
    marks = build_marks([el("Save", 100, 100, 50, 20)], SCREEN)
    assert resolve(marks, 1).center == (125, 110)
    with pytest.raises(ToolError, match="marks run 1-1"):
        resolve(marks, 2)
    with pytest.raises(ToolError, match="no accessibility marks"):
        resolve([], 1)


def test_element_at_prefers_the_smallest_containing_control():
    window = Element("panel", "Dialog", (0, 0, 800, 600))
    ok = el("OK", 100, 100)
    assert element_at([window, ok], 120, 110) is ok
    assert element_at([window, ok], 500, 500) is window
    assert element_at([window, ok], 900, 900) is None


def test_filter_marks_matches_every_word():
    marks = build_marks([el("Save file", 0, 0), el("Save", 0, 100, role="menuitem"), el("Open", 0, 200)], SCREEN)
    assert [m.name for m in filter_marks(marks, "save button")] == ["Save file"]
    assert len(filter_marks(marks, None)) == 3


def test_draw_marks_draws_on_a_copy_at_model_scale():
    scaler = Scaler.for_screen(*SCREEN)
    picture = Image.new("RGB", scaler.model_size, (255, 255, 255))
    marks = build_marks([el("Save", 960, 540, 200, 100)], SCREEN)
    drawn = draw_marks(picture, marks, scaler)
    assert picture.getpixel((683, 384)) == (255, 255, 255)  # the original is untouched
    x, y, w, h = scaler.bbox_to_model(marks[0].bbox)
    assert drawn.getpixel((x, y + h // 2)) != (255, 255, 255)  # the box's left edge
    assert drawn.getpixel((x + w // 2, y + h // 2)) == (255, 255, 255)  # the inside stays clear
    assert marks[0].to_model(scaler)["bbox"] == [x, y, w, h]
    assert draw_marks(picture, [], scaler).tobytes() == picture.tobytes()
