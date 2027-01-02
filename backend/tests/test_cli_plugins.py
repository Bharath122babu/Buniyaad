import json
import ssl
import subprocess
from pathlib import Path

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


def test_claude_resolves_bundle_before_changing_directory(client, monkeypatch, tmp_path):
    api, _ = client
    monkeypatch.chdir(tmp_path)
    pem = tmp_path / "trusted.pem"
    root = ssl.create_default_context().get_ca_certs(binary_form=True)[0]
    pem.write_text(ssl.DER_cert_to_PEM_cert(root), encoding="ascii")
    monkeypatch.setenv("FF_CLAUDE_CA_BUNDLE", pem.name)
    monkeypatch.setenv("CLAUDE_CODE_CERT_STORE", "bundled,system")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:8080")

    def run(command, **kwargs):
        env = kwargs["env"]
        assert Path(kwargs["cwd"]) != tmp_path
        assert env["NODE_EXTRA_CA_CERTS"] == str(pem)
        assert env["CLAUDE_CODE_CERT_STORE"] == "bundled,system"
        assert env["HTTPS_PROXY"] == "http://proxy.example:8080"
        assert "NODE_TLS_REJECT_UNAUTHORIZED" not in env
        result = {"subtype": "success", "result": "Campus pickup",
                  "usage": {"input_tokens": 5, "output_tokens": 3}}
        return subprocess.CompletedProcess(command, 0, json.dumps(result).encode(), b"")

    headers = session(api)
    monkeypatch.setattr(cli.subprocess, "run", run)
    data = dict(plugin="claude", description="Lunch for students", language="en", mode="new")
    response = api.post("/v1/launch/coach", headers=headers, json=data)
    assert response.status_code == 200
    assert len(response.json()) == 2


@pytest.mark.parametrize("bad_bundle", [True, False])
def test_certificate_errors_do_not_expose_cli_diagnostics(client, monkeypatch, tmp_path, bad_bundle):
    api, _ = client
    headers = session(api)
    monkeypatch.delenv("NODE_EXTRA_CA_CERTS", raising=False)
    if bad_bundle:
        pem = tmp_path / "invalid.pem"
        pem.write_text("not a certificate")
        monkeypatch.setenv("FF_CLAUDE_CA_BUNDLE", str(pem))
        monkeypatch.setattr(cli.subprocess, "run", lambda *a, **kw: pytest.fail("Unexpected CLI call"))
    else:
        monkeypatch.delenv("FF_CLAUDE_CA_BUNDLE", raising=False)
        monkeypatch.setattr(cli.subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(
            a[0], 1, b"API Error: Self-signed certificate detected. private details", b""
        ))
    response = api.post("/v1/launch/coach", headers=headers, json=dict(
        plugin="claude", description="Lunch for students", language="en", mode="new"
    ))
    assert response.status_code == 400
    assert "FF_CLAUDE_CA_BUNDLE" in response.text
    assert "private details" not in response.text


def test_claude_credit_error_is_distinct_from_tls(client, monkeypatch):
    api, _ = client
    headers = session(api)
    monkeypatch.delenv("FF_CLAUDE_CA_BUNDLE", raising=False)
    monkeypatch.delenv("NODE_EXTRA_CA_CERTS", raising=False)
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(
        a[0], 1, b'{"is_error":true,"result":"Credit balance is too low"}', b""
    ))
    response = api.post("/v1/launch/coach", headers=headers, json=dict(
        plugin="claude", description="Lunch for students", language="en", mode="new"
    ))
    assert response.status_code == 400
    assert "insufficient API credit" in response.text


@pytest.mark.parametrize("plugin, expected", [
    ("claude", {"ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR"}),
    ("codex", {"OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_HOME"}),
])
def test_cli_only_receives_its_own_credentials(monkeypatch, plugin, expected):
    keys = {"ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR",
            "OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_HOME"}
    for key in keys:
        monkeypatch.setenv(key, "test-only")
    monkeypatch.delenv("FF_CLAUDE_CA_BUNDLE", raising=False)
    monkeypatch.delenv("NODE_EXTRA_CA_CERTS", raising=False)

    def run(command, **kwargs):
        assert keys.intersection(kwargs["env"]) == expected
        return subprocess.CompletedProcess(command, 0, b"draft", b"")

    monkeypatch.setattr(subprocess, "run", run)
    assert cli._run(cli.COMMANDS[plugin], "prompt") == "draft"
