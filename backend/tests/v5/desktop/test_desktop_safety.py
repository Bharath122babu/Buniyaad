"""The safety gate (what waits for the founder's yes, what is never done) and the pause guard."""
from __future__ import annotations

import pytest

from ff.devices.desktop import DesktopActor, Element, specs
from ff.devices.desktop.backend import parse_keys
from ff.devices.desktop.safety import Paused, PauseGuard, SafetyGate, identity_number_kind
from ff.tools.spec import NeedsApproval, ToolContext, ToolError

gate = SafetyGate()


def button(name: str, role: str = "button") -> Element:
    return Element(role, name, (0, 0, 10, 10))


@pytest.mark.parametrize(
    "name",
    ["Send", "Submit", "Pay now", "Buy", "Place order", "Delete", "Remove", "Confirm",
     "Accept terms", "I agree", "Sign in", "Log in", "Quit", "Close window", "Close", "×",
     "Move to Trash? Delete", "Checkout", "Uninstall", "Transfer"],
)
def test_risky_controls_need_approval(name):
    verdict = gate.check_click(button(name), "Mail")
    assert verdict is not None
    assert name.strip() in verdict.title or name in verdict.detail


@pytest.mark.parametrize("name", ["Save", "Open", "Next", "Bold", "Sender details", "Settings", "Paste"])
def test_ordinary_controls_go_ahead(name):
    assert gate.check_click(button(name), "Mail") is None


def test_text_that_only_names_a_risky_word_is_not_a_control():
    label = Element("label", "Send us feedback", (0, 0, 10, 10))
    assert gate.check_click(label, "Help") is None


def test_unknown_target_in_a_payment_window_needs_approval():
    assert gate.check_click(None, "Checkout - Shop") is not None
    assert gate.check_click(None, "Untitled - gedit") is None
    assert gate.check_click(None, "") is None


@pytest.mark.parametrize(
    "text, kind",
    [
        ("2345 6789 0123", "an Aadhaar number"),
        ("my aadhaar is 234567890123", "an Aadhaar number"),
        ("ABCPE1234F", "a PAN"),
        ("ifsc SBIN0001234", "a bank IFSC code"),
        ("123-45-6789", "a social security number"),
        ("4111 1111 1111 1111", "a card number"),
        ("account 00112233445566", "a bank account number"),
    ],
)
def test_identity_numbers_are_detected(text, kind):
    assert identity_number_kind(text) == kind
    with pytest.raises(ToolError, match="never typed"):
        gate.check_type(text, None, "Form")


@pytest.mark.parametrize(
    "text",
    ["Call me on 9876543210", "+91 98765 43210", "Order total 1,250", "Meeting at 2026-12-29 10:30",
     "Hello world", "ABCDE12345"],
)
def test_ordinary_text_is_typed(text):
    assert identity_number_kind(text) is None
    assert gate.check_type(text, None, "Notes") is None


def test_password_fields_are_refused_even_with_her_yes():
    """Law 2: she types passwords herself. The old gate let a yes through; now the actor refuses, approved or not."""
    field = Element("password_text", "Password", (0, 0, 10, 10), frozenset({"focused", "password"}))
    with pytest.raises(ToolError) as e:
        gate.check_type("hunter2", field, "Bank")
    assert "she types passwords herself" in str(e.value).lower() and "hunter2" not in str(e.value)
    actor = DesktopActor.dry_run(elements=[field], window={"title": "Bank", "app": "bank"})
    try:
        for approved in (False, True):
            with pytest.raises(ToolError) as e:
                actor.type(ToolContext(run_id="r", task_id="t", agent="a", approved=approved), "hunter2")
            assert not isinstance(e.value, NeedsApproval) and "password" in str(e.value)
        assert not [a for a in actor.backend.actions if a["kind"] == "type"]   # nothing was typed
    finally:
        actor.close()
    # a sign-in screen whose field cannot be told still asks (it may not be a password)
    assert gate.check_type("x", None, "Sign in - Example") is not None


@pytest.mark.parametrize("keys", ["alt+f4", "ctrl+q", "cmd+q", "shift+Delete", "ctrl+w", "ctrl+alt+backspace"])
def test_quit_close_and_delete_shortcuts_need_approval(keys):
    assert gate.check_keys(parse_keys(keys), None, "Editor") is not None


@pytest.mark.parametrize("keys", ["ctrl+s", "enter", "ctrl+c ctrl+v", "alt+tab", "delete", "f4"])
def test_ordinary_shortcuts_go_ahead(keys):
    assert gate.check_keys(parse_keys(keys), None, "Editor") is None


def test_enter_on_a_focused_send_button_needs_approval():
    focused = Element("button", "Send", (0, 0, 10, 10), frozenset({"focused"}))
    assert gate.check_keys(parse_keys("enter"), focused, "Mail") is not None
    assert gate.check_keys(parse_keys("tab"), focused, "Mail") is None


def test_drop_on_trash_needs_approval():
    assert gate.check_drop(Element("icon", "Trash", (0, 0, 10, 10)), "Files") is not None
    assert gate.check_drop(Element("icon", "Documents", (0, 0, 10, 10)), "Files") is None


# --- the gate inside the tools ---------------------------------------------------------------------

def test_tools_raise_needs_approval_and_run_once_approved():
    send = Element("button", "Send", (100, 100, 80, 30))
    actor = DesktopActor.dry_run(elements=[send], window={"title": "Compose - Mail", "app": "mail"})
    try:
        click = next(s for s in specs(actor) if s.name == "computer.click")
        plain = ToolContext(run_id="r", task_id="t", agent="a")
        with pytest.raises(NeedsApproval) as asked:
            click.handler(plain, {"coordinate": [120, 110]})
        assert asked.value.title == "Click 'Send'?" and "Compose - Mail" in asked.value.detail
        assert actor.backend.actions == []
        approved = ToolContext(run_id="r", task_id="t", agent="a", approved=True)
        click.handler(approved, {"coordinate": [120, 110]})
        assert actor.backend.actions[-1]["kind"] == "click"
    finally:
        actor.close()


def test_identity_numbers_are_refused_even_when_approved():
    actor = DesktopActor.dry_run()
    try:
        typ = next(s for s in specs(actor) if s.name == "computer.type")
        with pytest.raises(ToolError, match="Aadhaar"):
            typ.handler(ToolContext(run_id="r", task_id="t", agent="a", approved=True), {"text": "2345 6789 0123"})
        assert actor.backend.actions == []
    finally:
        actor.close()


# --- pause guard -----------------------------------------------------------------------------------

def test_pause_guard_detects_the_founders_mouse():
    guard = PauseGuard(tolerance=3)
    guard.check((5, 5))  # no baseline yet
    guard.note((100, 100))
    guard.check((102, 98))  # jitter inside the tolerance
    with pytest.raises(Paused, match="mouse moved"):
        guard.check((300, 100))
    assert guard.paused
    with pytest.raises(Paused):
        guard.check((100, 100))
    guard.resume()
    assert not guard.paused
    guard.check((300, 100))  # resume starts a new baseline


def test_pause_and_resume_by_request():
    guard = PauseGuard()
    guard.pause("Esc pressed twice.")
    with pytest.raises(Paused, match="Esc pressed twice"):
        guard.check((0, 0), movement=False)
    guard.resume()
    guard.check((0, 0))


def test_user_mouse_movement_pauses_the_actor_until_resume():
    actor = DesktopActor.dry_run()
    try:
        ctx = ToolContext(run_id="r", task_id="t", agent="a")
        actor.click(ctx, coordinate=[100, 100])
        actor.backend.user_moves_mouse(400, 300)
        with pytest.raises(Paused):
            actor.type(ctx, "hello")
        assert actor.paused and actor.status()["paused"]
        # Reads still work while paused, and say so.
        obs = actor.screenshot(ctx)
        assert obs["paused"] is True and any("Paused" in n for n in obs["notes"])
        with pytest.raises(Paused):
            actor.key(ctx, "enter")
        actor.resume()
        actor.type(ctx, "hello")
        assert [a["kind"] for a in actor.backend.actions] == ["click", "type"]
    finally:
        actor.close()


def test_an_approved_action_is_not_paused_by_the_founders_approval_click():
    send = Element("button", "Send", (100, 100, 80, 30))
    actor = DesktopActor.dry_run(elements=[send])
    try:
        ctx = ToolContext(run_id="r", task_id="t", agent="a")
        actor.move(ctx, [10, 10])
        with pytest.raises(NeedsApproval):
            actor.click(ctx, coordinate=[120, 110])
        actor.backend.user_moves_mouse(900, 700)  # the founder clicks "Approve" in the UI
        actor.click(ToolContext(run_id="r", task_id="t", agent="a", approved=True), coordinate=[120, 110])
        assert actor.backend.actions[-1]["kind"] == "click"
    finally:
        actor.close()
