"""Stuck detector rules and the laws loader."""
from __future__ import annotations

import pytest

from ff.kernel import Laws, LawsError, MessageStep, StuckDetector, ToolStep


def feed(det: StuckDetector, steps):
    verdict = None
    for s in steps:
        verdict = det.record(s)
    return verdict


def test_not_stuck_while_making_progress():
    det = StuckDetector()
    v = feed(det, [ToolStep("fs.read", {"path": f"f{i}"}, f"text {i}") for i in range(10)])
    assert not v.stuck and v.rule is None and v.as_dict()["stuck"] is False


def test_repeat_same_action_and_observation_4x():
    det = StuckDetector()
    step = ToolStep("browser.click", {"ref": "e1", "button": "left"}, {"changed": False})
    verdicts = [det.record(step) for _ in range(4)]
    assert verdicts[2].rule == "doom_loop" and verdicts[2].severity == "ask"   # OpenCode asks first, at 3
    assert verdicts[3].rule == "repeat" and verdicts[3].severity == "stop"
    same_but_reordered = ToolStep("browser.click", {"button": "left", "ref": "e1"}, {"changed": False})
    assert det.record(same_but_reordered).rule == "repeat"


def test_repeat_error_same_action_3x():
    det = StuckDetector()
    v = feed(det, [ToolStep("terminal.run", {"cmd": "pytest"}, f"exit {i}", error=True) for i in range(3)])
    assert v.stuck and v.rule == "repeat_error" and v.severity == "stop"


def test_errors_on_different_calls_are_not_stuck():
    det = StuckDetector()
    v = feed(det, [ToolStep("fs.read", {"path": f"missing{i}"}, "not found", error=True) for i in range(3)])
    assert not v.stuck


def test_doom_loop_identical_calls_with_different_results():
    det = StuckDetector()
    v = feed(det, [ToolStep("computer.screenshot", {}, {"image": f"hash{i}"}) for i in range(3)])
    assert (v.rule, v.severity) == ("doom_loop", "ask")


def test_monologue_three_messages_without_tools_or_progress():
    det = StuckDetector()
    feed(det, [ToolStep("fs.read", {"path": "a"}, "x")])
    assert not det.record(MessageStep("I will now finish.")).stuck
    assert not det.record(MessageStep("Done, I think.")).stuck
    v = det.record(MessageStep("Here is the answer."))
    assert (v.rule, v.severity) == ("monologue", "stop")
    det.reset()
    assert not feed(det, [MessageStep("a"), MessageStep("b", progress=True), MessageStep("c")]).stuck


def test_ping_pong_over_six_steps():
    det = StuckDetector()
    a = ToolStep("browser.navigate", {"url": "https://x.test/a"}, "page a")
    b = ToolStep("browser.back", {}, "page b")
    verdicts = [det.record(s) for s in (a, b, a, b, a, b)]
    assert not any(v.stuck for v in verdicts[:5])
    assert verdicts[5].rule == "ping_pong"


def test_a_message_breaks_a_run_of_tool_calls_and_reset_forgets():
    det = StuckDetector()
    call = ToolStep("fs.read", {"path": "a"}, "x")
    feed(det, [call, call, MessageStep("thinking"), call, call])
    assert not det.check().stuck
    assert det.record(call).rule == "doom_loop"
    det.reset()
    assert not det.check().stuck
    with pytest.raises(TypeError):
        det.record("not a step")  # type: ignore[arg-type]


def test_thresholds_come_from_the_laws():
    det = StuckDetector(Laws(stuck_doom_loop=5, stuck_repeat=6))
    call = ToolStep("fs.read", {"path": "a"}, "x")
    assert not feed(det, [call] * 4).stuck
    assert det.record(call).rule == "doom_loop"


# ---- laws ---------------------------------------------------------------------------------------


def test_defaults_match_the_plan():
    laws = Laws.from_env({})
    assert (laws.max_depth, laws.max_children, laws.watchdog_interval_seconds) == (3, 8, 2.0)
    assert laws.root_budget.tokens == laws.root_tokens and laws.rank_of("desktop") < laws.rank_of("file")
    assert laws.rank_of("unknown") is None


def test_env_overrides_are_parsed_and_validated():
    laws = Laws.from_env({"FF_KERNEL_MAX_DEPTH": "2", "FF_KERNEL_CHILD_SHARE": "0.25", "PATH": "/bin"})
    assert (laws.max_depth, laws.child_share) == (2, 0.25)
    with pytest.raises(LawsError):
        Laws.from_env({"FF_KERNEL_MAX_DEPHT": "2"})                 # a typo is an error, not ignored
    with pytest.raises(LawsError):
        Laws.from_env({"FF_KERNEL_MAX_DEPTH": "three"})
    with pytest.raises(LawsError):
        Laws.from_env({"FF_KERNEL_MAX_DEPTH": "2.5"})
    with pytest.raises(LawsError):
        Laws.from_env({"FF_KERNEL_MAX_CHILDREN": "0"})
    with pytest.raises(LawsError):
        Laws.from_env({"FF_KERNEL_CHILD_SHARE": "0"})
    with pytest.raises(LawsError):
        Laws.from_env({"FF_KERNEL_LEASE_TTL_SECONDS": "inf"})


def test_laws_validate_in_code_too():
    with pytest.raises(LawsError):
        Laws(stuck_pingpong_steps=7)
    with pytest.raises(LawsError):
        Laws(max_depth=True)  # type: ignore[arg-type]
    with pytest.raises(LawsError):
        Laws(ranks=(("desktop", 1), ("desktop", 2)))
    with pytest.raises(Exception):
        Laws().max_depth = 9  # type: ignore[misc]  # frozen
