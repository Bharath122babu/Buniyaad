"""Map between the real screen and the smaller picture the model sees.

Models locate controls far better on a picture near XGA size than on a 4K screenshot, and the
picture costs fewer tokens. Following Anthropic's computer-use reference, the scaler picks the first
target whose aspect ratio is within 0.02 of the screen's and which is smaller than the screen; a
screen that matches none (or is already small) is shown at its own size.

Model coordinates are checked against the picture's bounds *before* conversion, so a model that
clicks at (1500, 20) on a 1280-wide picture gets an error naming the valid range instead of a click
somewhere unexpected.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from ff.tools.spec import ToolError

#: (name, width, height), tried in this order.
TARGETS: tuple[tuple[str, int, int], ...] = (
    ("XGA", 1024, 768),
    ("WXGA", 1280, 800),
    ("FWXGA", 1366, 768),
)
ASPECT_TOLERANCE = 0.02


def choose_target(width: int, height: int) -> tuple[str, int, int] | None:
    """The scaling target for a screen of ``width`` x ``height``, or None to keep the real size."""
    if width <= 0 or height <= 0:
        raise ValueError(f"screen size must be positive, got {width}x{height}")
    ratio = width / height
    for name, tw, th in TARGETS:
        if abs(tw / th - ratio) < ASPECT_TOLERANCE and tw < width:
            return name, tw, th
    return None


@dataclass(frozen=True)
class Scaler:
    screen_width: int
    screen_height: int
    model_width: int
    model_height: int
    target: str | None = None

    @classmethod
    def for_screen(cls, width: int, height: int, *, enabled: bool = True) -> "Scaler":
        chosen = choose_target(width, height) if enabled else None
        if chosen is None:
            return cls(width, height, width, height, None)
        name, tw, th = chosen
        return cls(width, height, tw, th, name)

    @property
    def sx(self) -> float:
        return self.model_width / self.screen_width

    @property
    def sy(self) -> float:
        return self.model_height / self.screen_height

    @property
    def scale(self) -> float:
        """Model pixels per screen pixel along x (<= 1). y differs by under 2% (see the tolerance)."""
        return self.sx

    @property
    def model_size(self) -> tuple[int, int]:
        return self.model_width, self.model_height

    @property
    def screen_size(self) -> tuple[int, int]:
        return self.screen_width, self.screen_height

    def check_model_point(self, point: Sequence[int], what: str = "coordinate") -> tuple[int, int]:
        if (
            not isinstance(point, (list, tuple))
            or len(point) != 2
            or not all(isinstance(v, int) and not isinstance(v, bool) for v in point)
        ):
            raise ToolError(f"{what} must be [x, y] with two whole numbers, got {point!r}.")
        x, y = point
        if not (0 <= x < self.model_width and 0 <= y < self.model_height):
            raise ToolError(
                f"{what} [{x}, {y}] is off the screenshot. Valid x is 0-{self.model_width - 1} and "
                f"valid y is 0-{self.model_height - 1} (the screenshot is "
                f"{self.model_width}x{self.model_height})."
            )
        return x, y

    def to_screen(self, point: Sequence[int], what: str = "coordinate") -> tuple[int, int]:
        """A model point (checked against the picture) as a screen pixel."""
        x, y = self.check_model_point(point, what)
        sxp = min(self.screen_width - 1, round(x / self.sx))
        syp = min(self.screen_height - 1, round(y / self.sy))
        return int(sxp), int(syp)

    def to_model(self, point: Sequence[int]) -> tuple[int, int]:
        """A screen pixel as a model point, clamped to the picture (the cursor may sit on an edge)."""
        x, y = point
        mx = min(self.model_width - 1, max(0, round(x * self.sx)))
        my = min(self.model_height - 1, max(0, round(y * self.sy)))
        return int(mx), int(my)

    def bbox_to_model(self, bbox: Sequence[int]) -> tuple[int, int, int, int]:
        x, y, w, h = bbox
        mx, my = round(x * self.sx), round(y * self.sy)
        return int(mx), int(my), max(1, round(w * self.sx)), max(1, round(h * self.sy))

    def region_to_screen(self, region: Sequence[int]) -> tuple[int, int, int, int]:
        """A model region [x0, y0, x1, y1] (x1, y1 exclusive) as a screen box (left, top, right, bottom)."""
        if (
            not isinstance(region, (list, tuple))
            or len(region) != 4
            or not all(isinstance(v, int) and not isinstance(v, bool) for v in region)
        ):
            raise ToolError(f"region must be [x0, y0, x1, y1] with four whole numbers, got {region!r}.")
        x0, y0, x1, y1 = region
        if not (0 <= x0 < x1 <= self.model_width and 0 <= y0 < y1 <= self.model_height):
            raise ToolError(
                f"region {list(region)} is not inside the screenshot. Need 0 <= x0 < x1 <= "
                f"{self.model_width} and 0 <= y0 < y1 <= {self.model_height}."
            )
        left = int(round(x0 / self.sx))
        top = int(round(y0 / self.sy))
        right = min(self.screen_width, max(left + 1, int(round(x1 / self.sx))))
        bottom = min(self.screen_height, max(top + 1, int(round(y1 / self.sy))))
        return left, top, right, bottom
