"""Task tree: A2A state machine, delegation laws, budget inheritance and roll-up (with concurrency)."""
from __future__ import annotations

import random
import threading

import pytest

from ff.kernel import (LEGAL, STATES, TERMINAL, Budget, BudgetExceeded, DelegationRefused, IllegalTransition,
                       KernelError, TaskNotFound, TaskStateError, UnknownRun)

from .helpers import working_child, working_root

# How to reach each state from a fresh (submitted) task.
PATHS = {
    "submitted": [], "working": ["working"], "input_required": ["working", "input_required"],
    "completed": ["working", "completed"], "failed": ["failed"], "canceled": ["canceled"], "rejected": ["rejected"],
}


@pytest.mark.parametrize("start", STATES)
@pytest.mark.parametrize("target", STATES)
def test_every_transition_is_legal_exactly_when_the_table_says(kernel, run, start, target):
    task = kernel.tasks.create_root(run, "router")
    for step in PATHS[start]:
        kernel.tasks.transition(task.id, step)
    if target in LEGAL[start]:
        view = kernel.tasks.transition(task.id, target, reason="test")
        assert view.state == target and view.state_reason == "test"
        assert (view.finished_at is not None) == (target in TERMINAL)
    else:
        with pytest.raises(IllegalTransition) as e:
            kernel.tasks.transition(task.id, target)
        assert (e.value.current, e.value.target) == (start, target)
        assert kernel.tasks.get(task.id).state == start


def test_terminal_states_are_final_and_every_change_is_an_event(kernel, run):
    task = kernel.tasks.create_root(run, "router")
    kernel.tasks.transition(task.id, "working")
    kernel.tasks.transition(task.id, "input_required", reason="asked the founder")
    kernel.tasks.transition(task.id, "working")
    done = kernel.tasks.transition(task.id, "completed", result={"answer": 42})
    assert done.result == {"answer": 42} and done.terminal
    assert all(not LEGAL[s] for s in TERMINAL)
    kinds = [(e.kind, e.data.get("to")) for e in kernel.events.read(run)]
    assert kinds == [("task_created", None), ("task_state", "working"), ("task_state", "input_required"),
                     ("task_state", "working"), ("task_state", "completed")]


def test_unknown_state_run_and_task_are_refused(kernel, run):
    task = kernel.tasks.create_root(run, "router")
    with pytest.raises(KernelError):
        kernel.tasks.transition(task.id, "paused")
    with pytest.raises(TaskNotFound):
        kernel.tasks.transition("t_missing", "working")
    with pytest.raises(UnknownRun):
        kernel.tasks.create_root("run_never_opened", "router")


def test_births_order_tasks_by_age(kernel, run):
    root = working_root(kernel, run)
    a = kernel.tasks.spawn(root.id, "coder")
    b = kernel.tasks.spawn(root.id, "tester")
    assert root.birth < a.birth < b.birth
    assert [c.id for c in kernel.tasks.children(root.id)] == [a.id, b.id]
    assert [x.id for x in kernel.tasks.run_tasks(run)] == [root.id, a.id, b.id]


# ---- delegation laws ----------------------------------------------------------------------------


def test_depth_law(kernel, run):
    t0 = working_root(kernel, run, "a0")
    t1 = working_child(kernel, t0.id, "a1")
    t2 = working_child(kernel, t1.id, "a2")
    t3 = working_child(kernel, t2.id, "a3")
    assert (t3.depth, t3.path, t3.agents) == (3, (t0.id, t1.id, t2.id), ("a0", "a1", "a2"))
    with pytest.raises(DelegationRefused) as e:
        kernel.tasks.spawn(t3.id, "a4")
    assert e.value.reason == "depth"


def test_fan_out_law_counts_every_child_ever_made(kernel, run):
    root = working_root(kernel, run)
    for i in range(8):
        child = kernel.tasks.spawn(root.id, f"w{i}", budget=Budget(10, 0, 1, 1))
        kernel.tasks.transition(child.id, "canceled")   # finished children still count
    with pytest.raises(DelegationRefused) as e:
        kernel.tasks.spawn(root.id, "w8", budget=Budget(10, 0, 1, 1))
    assert e.value.reason == "fan_out"
    assert kernel.tasks.get(root.id).child_count == 8


def test_fan_out_law_holds_under_concurrent_spawns(kernel, run):
    root = working_root(kernel, run)
    made, refused = [], []
    lock = threading.Lock()

    def spawn(i: int) -> None:
        try:
            child = kernel.tasks.spawn(root.id, f"w{i}", budget=Budget(10, 0, 1, 1))
            with lock:
                made.append(child.id)
        except DelegationRefused as e:
            with lock:
                refused.append(e.reason)

    threads = [threading.Thread(target=spawn, args=(i,)) for i in range(12)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(30)
    assert len(made) == 8 and refused == ["fan_out"] * 4
    assert len(kernel.tasks.children(root.id)) == 8


@pytest.mark.parametrize("agent", ["a0", "a1", "a2"])
def test_no_delegation_to_an_agent_on_the_own_chain(kernel, run, agent):
    t0 = working_root(kernel, run, "a0")
    t1 = working_child(kernel, t0.id, "a1")
    t2 = working_child(kernel, t1.id, "a2")
    with pytest.raises(DelegationRefused) as e:
        kernel.tasks.spawn(t2.id, agent)
    assert e.value.reason == "cycle"
    kernel.tasks.spawn(t2.id, "a3")   # a sibling branch may reuse names that are not on its own chain


def test_only_a_working_parent_can_delegate(kernel, run):
    root = kernel.tasks.create_root(run, "router")
    with pytest.raises(DelegationRefused) as e:
        kernel.tasks.spawn(root.id, "coder")
    assert e.value.reason == "parent_state"
    assert kernel.tasks.children(root.id) == []


# ---- budgets ------------------------------------------------------------------------------------


def test_child_gets_at_most_the_requested_share_of_what_is_left(kernel, run):
    root = working_root(kernel, run, budget=Budget(1000, 500, 100, 20))
    kernel.tasks.charge(root.id, tokens=200, tool_calls=4)
    asked = kernel.tasks.spawn(root.id, "coder", budget=Budget(5000, 100, 10, 2))
    assert asked.limit == Budget(800, 100, 10, 2)                  # min(requested, left)
    default = kernel.tasks.spawn(root.id, "tester")
    assert default.limit == Budget(400, 250, 50, 8)                # laws.child_share = 0.5 of what is left
    quarter = kernel.tasks.spawn(root.id, "reviewer", share=0.25)
    assert quarter.limit == Budget(200, 125, 25, 4)
    with pytest.raises(KernelError):
        kernel.tasks.spawn(root.id, "writer", budget=Budget(1), share=0.5)


def test_child_share_is_bounded_by_the_whole_chain(kernel, run):
    root = working_root(kernel, run, budget=Budget(1000, 0, 100, 10))
    mid = working_child(kernel, root.id, "lead", budget=Budget(900, 0, 100, 10))
    kernel.tasks.charge(working_child(kernel, root.id, "other", budget=Budget(800, 0, 10, 1)).id, tokens=800)
    # mid's own limit has 900 left, but the root only 200: the grandchild gets at most 200
    leaf = kernel.tasks.spawn(mid.id, "coder", budget=Budget(10_000, 0, 10, 1))
    assert leaf.limit.tokens == 200
    assert kernel.tasks.remaining(mid.id).tokens == 200


def test_delegation_refused_when_nothing_is_left_to_give(kernel, run):
    root = working_root(kernel, run, budget=Budget(100, 0, 10, 5))
    kernel.tasks.charge(root.id, tokens=100)
    with pytest.raises(DelegationRefused) as e:
        kernel.tasks.spawn(root.id, "coder")
    assert e.value.reason == "budget"


def test_charges_roll_up_and_an_ancestor_limit_refuses_without_charging(kernel, run):
    root = working_root(kernel, run, budget=Budget(100, 1000, 60, 10))
    a = working_child(kernel, root.id, "coder", budget=Budget(100, 1000, 60, 10))
    b = working_child(kernel, root.id, "tester", budget=Budget(100, 1000, 60, 10))
    left = kernel.tasks.charge(a.id, tokens=60, cost_micros=10, wall_seconds=1.5, tool_calls=1)
    assert left == Budget(40, 990, 58.5, 9)
    assert kernel.tasks.get(root.id).used == Budget(60, 10, 1.5, 1)
    with pytest.raises(BudgetExceeded) as e:
        kernel.tasks.charge(b.id, tokens=60, tool_calls=1)
    assert (e.value.task_id, e.value.dimension, e.value.limit, e.value.used) == (root.id, "tokens", 100, 60)
    assert kernel.tasks.get(b.id).used == Budget()                 # nothing charged anywhere
    assert kernel.tasks.get(root.id).used == Budget(60, 10, 1.5, 1)
    kernel.tasks.charge(b.id, tokens=40)                           # exactly up to the limit is allowed
    assert kernel.tasks.remaining(a.id).tokens == 0


def test_refund_gives_back_on_the_whole_chain_and_never_below_zero(kernel, run):
    root = working_root(kernel, run, budget=Budget(1000, 0, 100, 10))
    child = working_child(kernel, root.id, "coder", budget=Budget(500, 0, 50, 5))
    kernel.tasks.charge(child.id, tokens=300)                      # reserve the upper bound of a model call
    kernel.tasks.refund(child.id, tokens=180)                      # it used 120
    assert kernel.tasks.get(child.id).used.tokens == 120
    assert kernel.tasks.get(root.id).used.tokens == 120
    with pytest.raises(KernelError):
        kernel.tasks.refund(child.id, tokens=121)
    assert kernel.tasks.get(root.id).used.tokens == 120


def test_finished_task_cannot_be_charged(kernel, run):
    root = working_root(kernel, run)
    kernel.tasks.transition(root.id, "completed")
    with pytest.raises(TaskStateError):
        kernel.tasks.charge(root.id, tokens=1)
    with pytest.raises(ValueError):
        kernel.tasks.charge(root.id, tokens=-1)


def test_concurrent_charges_from_8_threads_never_overspend(kernel, run):
    root = working_root(kernel, run, budget=Budget(1000, 10_000, 3600, 10_000))
    kids = [working_child(kernel, root.id, f"w{i}", budget=Budget(400, 10_000, 3600, 10_000)) for i in range(4)]
    grand = [working_child(kernel, k.id, f"g{i}", budget=Budget(300, 10_000, 3600, 10_000))
             for i, k in enumerate(kids)]
    targets = [*kids, *grand]
    ok = [0] * 8
    errors: list[BaseException] = []
    start = threading.Barrier(8)

    def worker(i: int) -> None:
        rnd = random.Random(i)
        start.wait()
        for _ in range(60):
            task = rnd.choice(targets)
            try:
                kernel.tasks.charge(task.id, tokens=10, tool_calls=1)
                ok[i] += 1
            except BudgetExceeded:
                pass
            except BaseException as e:   # noqa: BLE001 - surfaced by the assert below
                errors.append(e)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(60)
    assert not errors
    used_root = kernel.tasks.get(root.id).used
    assert used_root.tokens == 10 * sum(ok) == 1000                # 4800 tokens asked, exactly 1000 granted
    assert used_root.tool_calls == sum(ok)
    for k, g in zip(kids, grand):
        kv, gv = kernel.tasks.get(k.id), kernel.tasks.get(g.id)
        assert kv.used.tokens <= kv.limit.tokens and gv.used.tokens <= gv.limit.tokens
        assert kv.used.tokens >= gv.used.tokens                    # the child's usage includes its child's
    assert sum(kernel.tasks.get(k.id).used.tokens for k in kids) == 1000


def test_cancel_cascades_to_unfinished_descendants(kernel, run):
    root = working_root(kernel, run)
    a = working_child(kernel, root.id, "coder")
    a1 = working_child(kernel, a.id, "tester")
    b = working_child(kernel, root.id, "writer")
    kernel.tasks.transition(b.id, "completed")
    canceled = kernel.tasks.cancel(root.id, "founder stopped it")
    assert canceled[0] == root.id and set(canceled) == {root.id, a.id, a1.id}
    assert kernel.tasks.get(b.id).state == "completed"
    assert kernel.tasks.get(a1.id).state_reason == f"ancestor {root.id} canceled: founder stopped it"
    with pytest.raises(IllegalTransition):
        kernel.tasks.cancel(root.id, "again")
