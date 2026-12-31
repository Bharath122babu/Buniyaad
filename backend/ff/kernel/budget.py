"""The four budget dimensions every task carries: model tokens, cost, wall time and tool calls."""
from __future__ import annotations

import math
from dataclasses import dataclass

from .errors import InvalidArgument

DIMENSIONS = ("tokens", "cost_micros", "wall_seconds", "tool_calls")


@dataclass(frozen=True)
class Budget:
    """An amount in each dimension. Invariant: every field is finite and >= 0.

    Cost is in micro-units of the run's currency (1_000_000 = one unit) so it stays an integer.
    Wall time is kept in whole milliseconds in the database; `wall_ms` rounds up, so a charge is
    never smaller than the time it records."""

    tokens: int = 0
    cost_micros: int = 0
    wall_seconds: float = 0.0
    tool_calls: int = 0

    def __post_init__(self) -> None:
        for name in ("tokens", "cost_micros", "tool_calls"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise InvalidArgument(f"budget {name} must be an int >= 0, got {value!r}")
        wall = self.wall_seconds
        if isinstance(wall, bool) or not isinstance(wall, (int, float)) or not math.isfinite(wall) or wall < 0:
            raise InvalidArgument(f"budget wall_seconds must be a finite number >= 0, got {wall!r}")

    @property
    def wall_ms(self) -> int:
        """Wall time in whole milliseconds, rounded up."""
        return math.ceil(self.wall_seconds * 1000)

    @classmethod
    def from_ms(cls, tokens: int, cost_micros: int, wall_ms: int, tool_calls: int) -> "Budget":
        """Build from the stored form (wall in milliseconds); negative inputs clamp to 0."""
        return cls(max(0, tokens), max(0, cost_micros), max(0, wall_ms) / 1000, max(0, tool_calls))

    def is_zero(self) -> bool:
        """True when every dimension is 0."""
        return self.tokens == 0 and self.cost_micros == 0 and self.wall_ms == 0 and self.tool_calls == 0

    def as_dict(self) -> dict[str, float]:
        return {"tokens": self.tokens, "cost_micros": self.cost_micros, "wall_seconds": self.wall_seconds,
                "tool_calls": self.tool_calls}
