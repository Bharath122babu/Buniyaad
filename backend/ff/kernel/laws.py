"""The numeric laws of the runtime, in one place: delegation, budgets, leases, mailboxes, payload sizes and
stuck thresholds. They are code, not prompt text: every kernel module reads them from a `Laws` value.

`Laws.from_env()` reads `FF_KERNEL_<FIELD>` (for example `FF_KERNEL_MAX_DEPTH=2`). Every value is
range-checked, and an unknown `FF_KERNEL_*` variable is an error, so a typo cannot silently leave a
default in force.
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass, field, fields
from typing import Mapping

from .budget import Budget
from .errors import LawsError

ENV_PREFIX = "FF_KERNEL_"

#: Global lease rank by resource kind (lower is acquired first). Coarse devices come before fine-grained
#: resources, so a call that needs the desktop and a file always takes the desktop first.
DEFAULT_RANKS: tuple[tuple[str, int], ...] = (
    ("desktop", 100), ("browser", 200), ("terminal", 300), ("editor", 400), ("file", 500), ("ledger", 600),
)

# field -> (minimum, maximum), both inclusive except where the check below says otherwise
_RANGES: dict[str, tuple[float, float]] = {
    "max_depth": (1, 8),
    "max_children": (1, 64),
    "child_share": (0.0, 1.0),           # exclusive at 0
    "root_tokens": (1, 10**9),
    "root_cost_micros": (0, 10**12),
    "root_wall_seconds": (1, 7 * 24 * 3600),
    "root_tool_calls": (1, 10**6),
    "lease_ttl_seconds": (0.05, 3600),
    "lease_wait_seconds": (0, 3600),
    "poll_max_seconds": (0.005, 5),
    "wait_grace_seconds": (0, 3600),
    "watchdog_interval_seconds": (0.05, 600),
    "mailbox_visibility_seconds": (0.05, 24 * 3600),
    "mailbox_max_deliveries": (1, 1000),
    "message_max_bytes": (64, 1 << 20),
    "board_value_max_bytes": (64, 16 << 20),
    "event_data_max_bytes": (64, 16 << 20),
    "stuck_repeat": (2, 100),
    "stuck_error_repeat": (2, 100),
    "stuck_monologue": (2, 100),
    "stuck_pingpong_steps": (4, 100),
    "stuck_doom_loop": (2, 100),
}


@dataclass(frozen=True)
class Laws:
    """Every numeric law. Invariant: each value is within its range (checked on construction)."""

    #: Deepest task in a tree; the root is depth 0, so 3 means root + three levels of delegation.
    max_depth: int = 3
    #: Children a task may ever create (counted over its whole life, not just the live ones).
    max_children: int = 8
    #: Share of the parent's remaining budget a child gets when the caller asks for no amount.
    child_share: float = 0.5
    root_tokens: int = 400_000
    root_cost_micros: int = 5_000_000
    root_wall_seconds: float = 3600.0
    root_tool_calls: int = 300
    #: A lease the holder stops renewing expires after this long.
    lease_ttl_seconds: float = 30.0
    #: Longest an older task waits for a lease before LeaseTimeout.
    lease_wait_seconds: float = 30.0
    #: Longest pause between two database polls of any waiter (lease waits, mailbox receives, event
    #: streams); waiters in this process are also woken at once, so this bounds only cross-process latency.
    poll_max_seconds: float = 0.25
    #: A wait row still open this long after its own deadline belongs to a dead waiter; the watchdog ends it.
    wait_grace_seconds: float = 5.0
    watchdog_interval_seconds: float = 2.0
    #: An unacknowledged message becomes deliverable again after this long.
    mailbox_visibility_seconds: float = 60.0
    #: A message delivered this many times without an ack is dead-lettered.
    mailbox_max_deliveries: int = 5
    message_max_bytes: int = 8192
    board_value_max_bytes: int = 256 * 1024
    event_data_max_bytes: int = 64 * 1024
    #: Stuck rules (see stuck.py): same action and observation N times; same action and error N times;
    #: N agent messages with no tool call and no progress; A/B alternation over N steps; N identical calls.
    stuck_repeat: int = 4
    stuck_error_repeat: int = 3
    stuck_monologue: int = 3
    stuck_pingpong_steps: int = 6
    stuck_doom_loop: int = 3
    ranks: tuple[tuple[str, int], ...] = field(default=DEFAULT_RANKS)

    def __post_init__(self) -> None:
        for f in fields(self):
            if f.name == "ranks":
                continue
            value = getattr(self, f.name)
            want_int = f.type in ("int", int)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise LawsError(f"law {f.name} must be a number, got {value!r}")
            if want_int and not isinstance(value, int):
                raise LawsError(f"law {f.name} must be an integer, got {value!r}")
            if not math.isfinite(value):
                raise LawsError(f"law {f.name} must be finite, got {value!r}")
            lo, hi = _RANGES[f.name]
            if f.name == "child_share":
                if not (lo < value <= hi):
                    raise LawsError(f"law child_share must be in (0, 1], got {value!r}")
            elif not (lo <= value <= hi):
                raise LawsError(f"law {f.name} must be in [{lo}, {hi}], got {value!r}")
        if self.stuck_pingpong_steps % 2:
            raise LawsError("law stuck_pingpong_steps must be even (pairs of A and B)")
        kinds = [k for k, _ in self.ranks]
        if len(set(kinds)) != len(kinds):
            raise LawsError("law ranks names a resource kind twice")
        for kind, rank in self.ranks:
            if not kind or isinstance(rank, bool) or not isinstance(rank, int):
                raise LawsError(f"law ranks has a bad entry {(kind, rank)!r}")

    @property
    def root_budget(self) -> Budget:
        """The budget a root task gets when the caller names none."""
        return Budget(self.root_tokens, self.root_cost_micros, float(self.root_wall_seconds), self.root_tool_calls)

    def rank_of(self, kind: str) -> int | None:
        """The default lease rank of a resource kind, or None when the kind has none."""
        return dict(self.ranks).get(kind)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "Laws":
        """Laws with each `FF_KERNEL_<FIELD>` override applied. Invariant: an unknown `FF_KERNEL_*` name
        or an unparsable value raises LawsError; nothing is silently ignored."""
        env = os.environ if environ is None else environ
        by_env = {ENV_PREFIX + f.name.upper(): f for f in fields(cls) if f.name != "ranks"}
        unknown = sorted(k for k in env if k.startswith(ENV_PREFIX) and k not in by_env)
        if unknown:
            raise LawsError(f"unknown kernel law variable(s): {', '.join(unknown)}")
        overrides: dict[str, int | float] = {}
        for name, f in by_env.items():
            raw = env.get(name)
            if raw is None:
                continue
            try:
                overrides[f.name] = int(raw.strip()) if f.type in ("int", int) else float(raw.strip())
            except ValueError:
                raise LawsError(f"{name}={raw!r} is not a valid {'integer' if f.type in ('int', int) else 'number'}"
                                ) from None
        return cls(**overrides)
