"""Live Plan Board integration test. Opt in explicitly to spend gateway tokens."""

import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from ff.api import create_app
from ff.runtime.models import V5OpenAIProvider
from ff.runtime.plan_board import ORDER

from .test_api import session, setup_sunita


@pytest.mark.skipif(
    os.getenv("FF_LIVE_PLAN") != "1", reason="requires live planning opt-in"
)
def test_all_stations(tmp_path):
    assert os.environ.get("FREELLMAPI_API_KEY")
    model = "openrouter:nvidia/nemotron-3.5-super-vl:free"
    provider = V5OpenAIProvider(
        "http://127.0.0.1:31415/v1",
        {tier: model for tier in ("small", "cheap", "strong")},
        ("127.0.0.1",),
        timeout_s=65,
        key_env="FREELLMAPI_API_KEY",
    )
    app = create_app(
        "sqlite:///" + (tmp_path / "plans.db").as_posix(),
        inline_jobs=True,
        runtime_options={"provider": provider, "drive": True},
    )
    rt = app.state.runtime
    with TestClient(app) as client:
        headers = session(client)
        bid, _ = setup_sunita(client, headers)
        path = f"/v1/businesses/{bid}/plan-board"

        def read():
            return client.get(path, headers=headers).raise_for_status().json()

        file = Path(__file__).resolve().parents[2] / "docs/service-desk-plan.md"
        doc = (
            client.post(
                path + "/documents",
                headers=headers,
                json={"name": file.name, "body": file.read_text(encoding="utf-8-sig")},
            )
            .raise_for_status()
            .json()["id"]
        )
        assert (
            client.get(path + "/documents/" + doc, headers=session(client)).status_code
            == 403
        )
        body = {"document": doc, "teams": list(ORDER)}
        pid = (
            client.post(path, headers=headers, json=body)
            .raise_for_status()
            .json()["id"]
        )
        assert client.post(path, headers=headers, json=body).status_code == 409
        end = time.monotonic() + 1800
        resumed = False
        while time.monotonic() < end:
            p = read()["plans"][0]
            active = [s["team"] for s in p["steps"] if s["state"] == "working"]
            assert len(active) == len(set(active)) <= 2
            if p["status"] == "paused" and not resumed:
                previous = {
                    i: s["output"]
                    for i, s in enumerate(p["steps"])
                    if s["state"] == "done"
                }
                client.post(
                    path + "/" + pid + "/resume", headers=headers
                ).raise_for_status()
                latest = read()["plans"][0]["steps"]
                assert all(
                    latest[i]["output"] == output for i, output in previous.items()
                )
                resumed = True
            elif p["status"] != "running":
                break
            time.sleep(2)
        assert p["status"] == "completed"
        assert {s["station"] for s in p["steps"]} == {
            d.name for d in rt.defs.values() if not d.system
        }
        assert all(s["state"] == "done" and s["output"] for s in p["steps"])
        assert p["steps"][0]["station"] == p["steps"][-1]["station"] == "Orchestrator"
        print(
            "Accepted handoffs",
            len(p["steps"]),
            "tokens",
            sum(s["tokens"] for s in p["steps"]),
        )
