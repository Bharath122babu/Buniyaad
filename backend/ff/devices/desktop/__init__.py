"""The desktop device: mouse, keyboard and screen for computer-use agents.

Build an actor for one of three modes and hand its tools to the runtime::

    actor = DesktopActor.dry_run()                      # default: records, touches nothing
    actor = DesktopActor.in_sandbox(width=1280, height=800)   # private Xvfb display
    actor = DesktopActor.drive(enable=True)             # the founder's real screen, opt-in
    tools = specs(actor)                                # computer.* ToolSpecs on "desktop:0"

The UI's Esc/Stop calls ``actor.stop()`` (or ``pause()``), and ``resume()`` hands control back.
"""
from .actor import DesktopActor, Observation, StaleFence, drag_path
from .backend import BackendError, DesktopBackend, Element, parse_keys
from .dryrun import DryRunBackend
from .marks import Mark, build_marks, draw_marks
from .safety import Paused, PauseGuard, SafetyGate, Verdict, identity_number_kind
from .sandbox import Sandbox
from .scaling import Scaler, choose_target
from .tools import specs

__all__ = [
    "BackendError", "DesktopActor", "DesktopBackend", "DryRunBackend", "Element", "Mark",
    "Observation", "Paused", "PauseGuard", "SafetyGate", "Sandbox", "Scaler", "StaleFence",
    "Verdict", "build_marks", "choose_target", "drag_path", "draw_marks", "identity_number_kind",
    "parse_keys", "specs",
]
