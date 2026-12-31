"""Set-of-marks: number the controls on screen so the agent can say "click 7".

Accessibility elements are clipped to the screen, de-duplicated, put in reading order (top to
bottom, then left to right) and numbered from 1. The numbers are drawn on a copy of the model's
screenshot. Ids are only meaningful against the screenshot they were drawn on; the actor keeps the
latest set and resolves ``mark`` against it.

When the platform gives no accessibility tree the list is empty and the agent uses coordinates.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

from PIL import Image, ImageDraw

from ff.tools.spec import ToolError

from .backend import BBox, Element, Point
from .scaling import Scaler

MAX_MARKS = 150
MIN_SIDE = 4
#: Rows whose tops are closer than this many pixels read as one row.
ROW_SLACK = 8

_COLORS = ((230, 57, 70), (29, 120, 220), (40, 160, 90), (200, 120, 20), (140, 70, 200))


@dataclass(frozen=True)
class Mark:
    id: int
    role: str
    name: str
    #: Screen pixels (x, y, width, height).
    bbox: BBox
    element: Element

    @property
    def center(self) -> Point:
        x, y, w, h = self.bbox
        return x + w // 2, y + h // 2

    def to_model(self, scaler: Scaler) -> dict[str, object]:
        return {"id": self.id, "role": self.role, "name": self.name,
                "bbox": list(scaler.bbox_to_model(self.bbox))}


def _clip(bbox: BBox, screen: tuple[int, int]) -> BBox | None:
    x, y, w, h = bbox
    sw, sh = screen
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(sw, x + w), min(sh, y + h)
    if x1 - x0 < MIN_SIDE or y1 - y0 < MIN_SIDE:
        return None
    return x0, y0, x1 - x0, y1 - y0


def build_marks(elements: Iterable[Element], screen: tuple[int, int],
                limit: int = MAX_MARKS) -> list[Mark]:
    kept: list[tuple[BBox, Element]] = []
    seen: set[tuple[BBox, str, str]] = set()
    for el in elements:
        box = _clip(el.bbox, screen)
        if box is None:
            continue
        key = (box, el.role, el.name)
        if key in seen:
            continue
        seen.add(key)
        kept.append((box, el))
    kept.sort(key=lambda item: (item[0][1] // ROW_SLACK, item[0][0]))
    return [Mark(i, el.role, el.name, box, el) for i, (box, el) in enumerate(kept[:limit], start=1)]


def filter_marks(marks: Sequence[Mark], query: str | None) -> list[Mark]:
    if not query:
        return list(marks)
    words = query.lower().split()
    return [m for m in marks if all(w in f"{m.role} {m.name}".lower() for w in words)]


def resolve(marks: Sequence[Mark], mark_id: int) -> Mark:
    for m in marks:
        if m.id == mark_id:
            return m
    if not marks:
        raise ToolError(
            f"There is no mark {mark_id}: this screen has no accessibility marks. "
            "Click by coordinate instead."
        )
    raise ToolError(
        f"There is no mark {mark_id} on the latest screenshot (marks run 1-{len(marks)}). "
        "Take a new screenshot if the screen changed."
    )


def element_at(elements: Sequence[Element], x: int, y: int) -> Element | None:
    """The smallest element containing the point: the most specific control under it."""
    hits = [el for el in elements if el.contains(x, y)]
    return min(hits, key=lambda el: el.area) if hits else None


def draw_marks(image: Image.Image, marks: Sequence[Mark], scaler: Scaler) -> Image.Image:
    """A copy of ``image`` (already at model size) with each mark's box and number drawn on it."""
    out = image.copy()
    if not marks:
        return out
    draw = ImageDraw.Draw(out)
    for m in marks:
        color = _COLORS[m.id % len(_COLORS)]
        x, y, w, h = scaler.bbox_to_model(m.bbox)
        draw.rectangle([x, y, x + w - 1, y + h - 1], outline=color, width=2)
        label = str(m.id)
        lw, lh = 7 * len(label) + 4, 12
        ly = y - lh if y - lh >= 0 else y
        draw.rectangle([x, ly, x + lw, ly + lh], fill=color)
        draw.text((x + 2, ly), label, fill=(255, 255, 255))
    return out
