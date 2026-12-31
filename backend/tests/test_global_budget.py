from concurrent.futures import ThreadPoolExecutor

import pytest

from ff.agentsys.ledger import Ledger, LIMIT
from ff.agentsys.providers import OpenAICompatProvider, ProviderError


def test_atomic(tmp_path):
    path = tmp_path / "db"
    ledger = Ledger(path)
    def spend(_):
        try:
            return ledger.reserve(LIMIT // 4, "local", "chat")
        except ValueError:
            return None
    with ThreadPoolExecutor(8) as pool:
        ids = list(filter(None, pool.map(spend, range(16))))
    assert len(ids) == 4
    assert Ledger(path).report()["warnings"] == [50, 70, 85, 95]
    ledger.reconcile(ids[0], {})
    assert ledger.report()["remaining"] == 0
    ledger.reconcile(ids[0], dict(prompt_tokens=10, completion_tokens=5,
        prompt_tokens_details=dict(cached_tokens=6), completion_tokens_details=dict(reasoning_tokens=3)))
    ledger.reconcile(ids[0], dict(prompt_tokens=0, completion_tokens=0))
    assert Ledger(path).report()["remaining"] == LIMIT // 4 - 15


def test_remote_block():
    provider = OpenAICompatProvider("https://example.invalid", {}, ("example.invalid",))
    with pytest.raises(ProviderError, match="accounting"):
        provider.complete(agent="test", tier="small", messages=[], tools=[], max_tokens=10)


def test_measured_selection():
    import json
    from pathlib import Path
    from ff.runtime.measured_routes import select
    config = json.loads((Path(__file__).parents[1] / "model-registry.json").read_text())
    def choose():
        return select(config, "code", 500, 100, ["tools"])
    assert choose() is None
    for name, successes, cost in [("bad", 17, 1), ("a", 18, 19), ("b", 20, 20)]:
        config["models"].append(dict(id=name, verified=["tools"], context_window=600,
            max_output=100, benchmarks={"code":dict(tasks=20, successes=successes,
            total_charge=cost, tool_accuracy=1)}))
    assert choose() == "b"


def test_timeout_holds(tmp_path, monkeypatch):
    from ff.agentsys import ledger
    db = Ledger(tmp_path / "db")
    monkeypatch.setattr(ledger, "Ledger", lambda: db)
    class Stub:
        _host = "127.0.0.1"
        @ledger.metered
        def post(self, body):
            raise TimeoutError
    with pytest.raises(TimeoutError):
        Stub().post({"input":["example"]})
    assert db.report()["groups"][0]["held"] > 0


def test_smoke_cap_is_persistent_and_counts_holds(tmp_path):
    from ff.agentsys.ledger import agent_name
    path = tmp_path / "usage"
    token = agent_name.set("astra-smoke")
    try:
        idx = Ledger(path).reserve(100000, "test", "chat")
        with pytest.raises(ValueError, match="smoke"):
            Ledger(path).reserve(1, "test", "chat")
        Ledger(path).reconcile(idx, {"prompt_tokens": 1, "completion_tokens": 2})
        Ledger(path).reserve(99997, "test", "chat")
    finally:
        agent_name.reset(token)
