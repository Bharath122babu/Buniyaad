import json

import pytest
from fastapi.testclient import TestClient

from ff.api import create_app
from ff.providers import cli
from .test_api import session


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("FF_PLAN_PLUGINS", "claude,codex")
    monkeypatch.setattr(cli.shutil, "which", lambda name: str(tmp_path / name))
    meter = cli.ledger.Ledger()
    with TestClient(create_app("sqlite://", inline_jobs=True)) as client:
        yield client, meter


@pytest.mark.parametrize("plugin", ["claude", "codex"])
def test_coach_uses_selected_cli_and_counts_tokens(client, monkeypatch, plugin):
    api, meter = client
    prompts = []

    def run(command, prompt):
        assert command[0].endswith(plugin)
        assert "Lunch for students" not in command
        prompts.append(prompt)
        if plugin == "claude":
            return json.dumps({
                "subtype": "success", "is_error": False, "result": "Campus pickup",
                "usage": {"input_tokens": 5, "cache_read_input_tokens": 4,
                          "cache_creation_input_tokens": 1, "output_tokens": 3},
            })
        return "\n".join(json.dumps(event) for event in [
            {"type": "item.completed", "item": {"type": "agent_message", "text": "Campus pickup"}},
            {"type": "turn.completed", "usage": {"input_tokens": 10, "cached_input_tokens": 4,
                                                 "output_tokens": 3}},
        ])

    monkeypatch.setattr(cli, "_run", run)
    assert api.get("/v1/config").json()["plan_plugins"] == ["claude", "codex"]
    data = dict(plugin=plugin, description="Lunch for students", language="en", mode="new")
    assert api.post("/v1/launch/coach", json=data).status_code == 401
    response = api.post("/v1/launch/coach", headers=session(api), json=data)
    assert response.status_code == 200
    assert [(r["input"], r["output"]) for r in response.json()] == [(10, 3), (10, 3)]
    assert len(prompts) == 2 and "Campus pickup" in prompts[1]
    groups = meter.report()["groups"]
    assert sum(row["confirmed"] for row in groups) == 26
    assert sum(row["cached"] for row in groups) == 8


def test_disabled_or_failed_plugin_never_falls_back(client, monkeypatch):
    api, _ = client
    headers = session(api)
    data = dict(plugin="codex", description="Lunch for students", language="en", mode="new")
    assert api.post("/v1/launch/coach", headers=headers, json=dict(data, plugin="other")).status_code == 422
    monkeypatch.setattr(cli, "_run", lambda *_: '{"type":"turn.failed","error":"private details"}')
    result = api.post("/v1/launch/coach", headers=headers, json=data)
    assert result.status_code == 400
    assert "private details" not in result.text
    monkeypatch.delenv("FF_PLAN_PLUGINS")
    assert cli.enabled_plugins() == {}
