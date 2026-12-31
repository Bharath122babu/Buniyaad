"""The actor: fencing tokens, one worker for every caller, stop, history and drag paths."""
from __future__ import annotations

import threading
import time

import pytest

from ff.devices.desktop import DesktopActor, StaleFence, drag_path
from ff.devices.desktop.dryrun import DryRunBackend
from ff.devices.desktop.safety import Paused
from ff.tools.spec import ToolContext, ToolError


def ctx(fence: int | None = None, **kw) -> ToolContext:
    fences = {} if fence is None else {"desktop:0": fence}
    return ToolContext(run_id="r", task_id="t", agent="a", fences=fences, **kw)


@pytest.fixture
def actor():
    a = DesktopActor.dry_run()
    yield a
    a.close()


def test_older_fences_are_rejected(actor):
    actor.move(ctx(5), [10, 10])
    actor.move(ctx(5), [20, 20])  # same lease, still accepted
    actor.move(ctx(7), [30, 30])  # a newer lease takes over
    with pytest.raises(StaleFence, match="Fence 5 .* older than 7"):
        actor.move(ctx(5), [40, 40])
    with pytest.raises(StaleFence):
        actor.screenshot(ctx(6))  # reads are fenced too
    with pytest.raises(StaleFence, match="without that lease"):
        actor.move(ctx(None), [40, 40])
    assert [a["x"] for a in actor.backend.actions] == [10, 20, 30]
    assert actor.status()["newest_fence"] == 7


def test_unfenced_use_works_until_a_lease_is_seen(actor):
    actor.move(ctx(None), [10, 10])
    actor.move(ctx(1), [11, 11])
    with pytest.raises(StaleFence):
        actor.move(ctx(None), [12, 12])


class SlowBackend(DryRunBackend):
    """Records whether two actions ever overlap."""

    def __init__(self):
        super().__init__()
        self.active = 0
        self.overlap = False
        self.order: list[str] = []
        self._count_lock = threading.Lock()

    def click(self, x, y, button="left", count=1, modifiers=()):
        with self._count_lock:
            self.active += 1
            self.overlap |= self.active > 1
        time.sleep(0.01)
        super().click(x, y, button, count, modifiers)
        self.order.append(threading.current_thread().name)
        with self._count_lock:
            self.active -= 1


def test_concurrent_callers_never_interleave():
    backend = SlowBackend()
    actor = DesktopActor(backend, mode="dry_run", settle=0)
    try:
        errors: list[BaseException] = []

        def agent(n: int) -> None:
            try:
                for i in range(5):
                    actor.click(ctx(approved=True), coordinate=[10 + n, 10 + i])
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=agent, args=(n,)) for n in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert not errors
        assert not backend.overlap
        assert len(backend.order) == 20 and set(backend.order) == {"desktop-actor-0"}
    finally:
        actor.close()


class BlockingBackend(DryRunBackend):
    def __init__(self):
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()

    def move(self, x, y):
        self.entered.set()
        self.release.wait(5)
        super().move(x, y)


def test_stop_drops_queued_commands_and_pauses():
    backend = BlockingBackend()
    actor = DesktopActor(backend, mode="dry_run", settle=0)
    results: list[object] = []
    try:
        first = threading.Thread(target=lambda: results.append(actor.move(ctx(), [5, 5])))
        first.start()
        assert backend.entered.wait(5)

        def queued() -> None:
            try:
                actor.click(ctx(), coordinate=[50, 50])
            except Paused as exc:
                results.append(exc)

        second = threading.Thread(target=queued)
        second.start()
        deadline = time.monotonic() + 5
        while actor.queued == 0 and time.monotonic() < deadline:
            time.sleep(0.005)
        assert actor.stop() == 1
        backend.release.set()
        first.join(5)
        second.join(5)
        assert any(isinstance(r, Paused) for r in results)
        assert actor.paused
        assert [a["kind"] for a in backend.actions] == ["move"]
        with pytest.raises(Paused, match="pressed stop"):
            actor.click(ctx(), coordinate=[50, 50])
        actor.resume()
        actor.click(ctx(), coordinate=[50, 50])
    finally:
        backend.release.set()
        actor.close()


def test_cancelled_calls_do_not_run(actor):
    c = ctx()
    c.cancel.set()
    with pytest.raises(ToolError, match="cancelled"):
        actor.move(c, [10, 10])
    assert actor.backend.actions == []


def test_history_keeps_the_last_three_pictures(actor):
    for i in range(5):
        actor.move(ctx(), [i, i])
    shots = actor.recent_screenshots()
    assert len(shots) == 3
    assert [s["action"] for s in shots] == ["moved to [2, 2]", "moved to [3, 3]", "moved to [4, 4]"]
    assert all(s["image_png_b64"] for s in shots)


def test_closed_actor_refuses_commands():
    a = DesktopActor.dry_run()
    a.close()
    with pytest.raises(ToolError, match="closed"):
        a.screenshot()


def test_drag_path_travels_in_steps():
    path = drag_path((0, 0), (400, 0))
    assert path[0] == (0, 0) and path[-1] == (400, 0)
    assert len(path) == 12 and all(b[0] > a[0] for a, b in zip(path, path[1:], strict=False))
    assert drag_path((5, 5), (5, 5)) == [(5, 5), (5, 5)]
    assert len(drag_path((0, 0), (5000, 5000))) == 20
