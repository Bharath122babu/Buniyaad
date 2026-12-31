"""The per-agent evals (15 tasks each, the ci set offline) and the phone event."""
from __future__ import annotations

import json

from ff.evals import EVALS_DIR, load_tasks, run_evals
from ff.runtime.agents import roster

from tests.v5.runtime.harness import FakeModel, call, done, evs, manual_task, runtime, wait_task


def test_every_agent_has_fifteen_checked_tasks(tmp_path):
    rt = runtime(tmp_path)
    seen = {}
    for d in sorted(p for p in EVALS_DIR.iterdir() if p.is_dir() and not p.name.startswith("_")):
        agent, tasks = load_tasks(d)
        seen[agent] = tasks
        assert len(tasks) == 15 and all(t["check"] for t in tasks), agent
        assert 2 <= sum(1 for t in tasks if t.get("ci")) <= 5, agent
    assert set(seen) == {d.name for d in roster(rt.defs)}


def test_the_ci_set_runs_offline_against_the_scripted_provider(tmp_path):
    agents = ["Backend Builder", "Verifier", "Personal Assistant", "Content Writer", "Market Researcher"]
    report = run_evals(agents=agents, ci_only=True, out=str(tmp_path / "report.json"))
    s = report["summary"]
    assert s["tasks"] == 2 * len(agents) and s["failed"] == 0, [r for r in report["results"] if not r["passed"]]
    assert s["model"] == "scripted" and s["tokens"] > 0
    saved = json.loads((tmp_path / "report.json").read_text())
    r = saved["results"][0]
    assert {"id", "agent", "passed", "reasons", "state", "tokens", "steps", "seconds"} <= set(r)


def test_phone_sent_names_the_topic_and_never_the_destination(tmp_path):
    model = FakeModel({"Personal Assistant": [call("phone.notify", {"topic": "run_finished", "text": "Done."}), done()]})
    rt = runtime(tmp_path, provider=model)

    class Phone:
        name = "webhook"

        def send(self, title, text, topic):
            pass

        def secrets(self):
            return ("https://hooks.example/secret",)
    rt.v101.notifier.channel = Phone()
    rt.v101.notifier.quiet = None
    t = wait_task(rt, manual_task(rt, "Personal Assistant"))
    [sent] = evs(rt, t.run_id, "phone_sent")
    assert sent.data == {"topic": "run_finished"}
    assert "hooks.example" not in json.dumps([e.data for e in rt.kernel.events.read(t.run_id, 0, 1000)])
