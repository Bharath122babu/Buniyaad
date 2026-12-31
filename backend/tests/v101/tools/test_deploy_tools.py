"""Deploy tools against a scripted fake `docker` (Docker's daemon is not running here) and a local HTTP server."""
from __future__ import annotations

import json
import os
import shutil
import stat
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from ff.tools.deploy import DeployTools
from ff.tools.spec import NeedsApproval, ToolError

from .conftest import approved

CONFIG = {"name": "shop", "services": {
    "web": {"build": {"context": "/ws", "dockerfile": "Dockerfile", "args": {"APP_VERSION": "1"}},
            "ports": [{"target": 8000, "published": "8000", "protocol": "tcp", "mode": "ingress"}],
            "environment": {"DATABASE_URL": "postgres://user:hunter2@db/shop", "DEBUG": "0"},
            "depends_on": {"db": {"condition": "service_healthy"}}, "healthcheck": {"test": ["CMD", "true"]}},
    "db": {"image": "postgres:16", "environment": ["POSTGRES_PASSWORD=supersecret"], "volumes": [{"type": "volume"}]}},
    "volumes": {"pgdata": {}}, "networks": {"default": {}}}

FAKE = r'''#!PYTHON
import json, os, sys
args = sys.argv[1:]
open(os.environ.get("FAKE_LOG", "LOG"), "a").write(json.dumps(args) + "\n")
if args[:1] == ["version"]:
    print("29.0.0"); sys.exit(0)
if args[:2] == ["compose", "version"]:
    print("Docker Compose version v2.30.0"); sys.exit(0)
if args[:1] == ["compose"] and "config" in args:
    if os.environ.get("FAKE_BAD"):
        print("services.web.ports must be a list", file=sys.stderr); sys.exit(15)
    print(json.dumps(CONFIG)); sys.exit(0)
if args[:1] == ["build"]:
    print("#1 [internal] load build definition", file=sys.stderr)
    print("#9 naming to docker.io/library/shop:dev done", file=sys.stderr); sys.exit(0)
if args[:2] == ["image", "inspect"]:
    print("sha256:abc123"); sys.exit(0)
if args[:1] == ["compose"] and "up" in args:
    print(" Container shop-web-1  Healthy", file=sys.stderr); sys.exit(0)
if args[:1] == ["compose"] and "ps" in args:
    print(json.dumps({"Service": "web", "Name": "shop-web-1", "State": "running", "Health": "healthy",
                      "Publishers": [{"PublishedPort": 8000}]})); sys.exit(0)
if args[:1] == ["compose"] and "down" in args:
    sys.exit(0)
sys.exit(2)
'''


@pytest.fixture
def fake_docker(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    script = bindir / "docker"
    script.write_text(FAKE.replace("PYTHON", sys.executable).replace("CONFIG", repr(CONFIG)))
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "docker-calls.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    return script, log


def calls(log: Path) -> list[list[str]]:
    return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []


@pytest.fixture
def deploy(ws, scratch, fake_docker, monkeypatch):
    # FAKE_LOG must reach the fake: it is not one of Docker's variables, so add it to what is passed through.
    monkeypatch.setattr("ff.tools.deploy.DOCKER_ENV", ("PATH", "HOME", "FAKE_LOG", "FAKE_BAD"))
    (ws / "Dockerfile").write_text("FROM python:3.13-slim\n")
    (ws / "compose.yaml").write_text("services: {}\n")
    return DeployTools(ws, scratch=scratch, docker=str(fake_docker[0]))


def test_tiers(deploy):
    tiers = {s.name: s.tier for s in deploy.specs()}
    assert tiers == {"deploy.compose_config": "T0", "deploy.health_check": "T0", "deploy.docker_build": "T2",
                     "deploy.compose_up": "T2", "deploy.compose_down": "T2"}


def test_compose_config_hides_values(deploy, ctx, fake_docker):
    out = deploy.compose_config(ctx)
    assert out["valid"] and out["file"] == "compose.yaml" and out["project"] == "shop"
    web = next(s for s in out["services"] if s["name"] == "web")
    assert web["environment"] == ["DATABASE_URL", "DEBUG"] and web["build"]["args"] == ["APP_VERSION"]
    assert web["depends_on"] == ["db"] and web["healthcheck"] and web["ports"][0]["published"] == "8000"
    db = next(s for s in out["services"] if s["name"] == "db")
    assert db["environment"] == ["POSTGRES_PASSWORD"]
    text = json.dumps(out)
    assert "hunter2" not in text and "supersecret" not in text
    assert calls(fake_docker[1])[-1] == ["compose", "-f", "compose.yaml", "config", "--no-interpolate",
                                         "--format", "json"]


def test_compose_config_invalid(deploy, ctx, monkeypatch):
    monkeypatch.setenv("FAKE_BAD", "1")
    out = deploy.compose_config(ctx)
    assert out == {"file": "compose.yaml", "valid": False, "error": "services.web.ports must be a list"}


def test_docker_build_needs_approval_and_refuses_secret_args(deploy, ctx, fake_docker):
    with pytest.raises(NeedsApproval) as asked:
        deploy.docker_build(ctx, "shop:dev", build_args={"APP_VERSION": "1"})
    assert asked.value.kind == "docker_build" and "Dockerfile: Dockerfile" in asked.value.detail
    assert calls(fake_docker[1]) == []                 # nothing ran before the yes
    with pytest.raises(ToolError, match="looks like a secret"):
        deploy.docker_build(approved(ctx), "shop:dev", build_args={"API_TOKEN": "x"})
    with pytest.raises(ToolError, match="not an image tag"):
        deploy.docker_build(approved(ctx), "Shop Dev")
    out = deploy.docker_build(approved(ctx), "shop:dev", build_args={"APP_VERSION": "1"}, target="runtime")
    assert out["built"] and out["image_id"] == "sha256:abc123" and "naming to" in out["log_tail"]
    build = next(c for c in calls(fake_docker[1]) if c[0] == "build")
    assert build[:4] == ["build", "--progress=plain", "-t", "shop:dev"]
    assert "--build-arg" in build and "APP_VERSION=1" in build and build[-3:-1] == ["--target", "runtime"]


def test_build_paths_stay_in_workspace(deploy, ctx):
    with pytest.raises(ToolError):
        deploy.docker_build(approved(ctx), "x:1", context="..")
    with pytest.raises(ToolError, match="no Dockerfile"):
        deploy.docker_build(approved(ctx), "x:1", dockerfile="missing/Dockerfile")


def test_compose_up_shows_ports_then_runs(deploy, ctx, fake_docker):
    with pytest.raises(NeedsApproval) as asked:
        deploy.compose_up(ctx, services=["web"])
    assert "Services: web" in asked.value.detail and "8000" in asked.value.detail
    out = deploy.compose_up(approved(ctx), services=["web"])
    assert out["started"] and out["containers"][0]["Health"] == "healthy"
    up = next(c for c in calls(fake_docker[1]) if "up" in c)
    assert up == ["compose", "-f", "compose.yaml", "up", "--detach", "--wait", "--wait-timeout", "120", "--build", "web"]
    with pytest.raises(ToolError, match="not a Compose service name"):
        deploy.compose_up(approved(ctx), services=["web; rm -rf /"])


def test_compose_down_warns_about_volumes(deploy, ctx, fake_docker):
    with pytest.raises(NeedsApproval) as asked:
        deploy.compose_down(ctx, remove_volumes=True)
    assert "DELETES its named volumes" in asked.value.detail
    out = deploy.compose_down(approved(ctx), remove_volumes=True)
    assert out["stopped"] and out["volumes_removed"]
    assert calls(fake_docker[1])[-1] == ["compose", "-f", "compose.yaml", "down", "--remove-orphans", "--volumes"]


def test_no_compose_file(ws, scratch, fake_docker, ctx):
    d = DeployTools(ws, scratch=scratch, docker=str(fake_docker[0]))
    with pytest.raises(ToolError, match="no Compose file"):
        d.compose_config(ctx)


def test_docker_missing(ws, ctx, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name, *a, **k: None)
    (ws / "compose.yaml").write_text("services: {}\n")
    d = DeployTools(ws)
    assert d.available()[0] is False
    with pytest.raises(ToolError, match="Docker is not installed"):
        d.compose_config(ctx)
    with pytest.raises(ToolError, match="Docker is not installed"):
        d.compose_down(approved(ctx))


@pytest.mark.skipif(shutil.which("docker") is None, reason="docker CLI not installed")
def test_real_docker_without_daemon(ws, ctx):
    probe = os.popen("docker version --format '{{.Server.Version}}' 2>/dev/null").read().strip()
    if probe:
        pytest.skip("a Docker daemon is running here")
    (ws / "Dockerfile").write_text("FROM scratch\n")
    with pytest.raises(ToolError, match="daemon is not reachable"):
        DeployTools(ws).docker_build(approved(ctx), "x:1")


class _Health(BaseHTTPRequestHandler):
    hits = 0

    def do_GET(self):
        type(self).hits += 1
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "https://example.com/")
            self.end_headers()
            return
        ready = type(self).hits >= 3 or self.path != "/slow"
        self.send_response(200 if ready else 503)
        self.end_headers()
        self.wfile.write(b'{"status": "ok"}' if ready else b"starting")

    def log_message(self, *a):
        pass


@pytest.fixture
def health_server():
    _Health.hits = 0
    httpd = HTTPServer(("127.0.0.1", 0), _Health)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()
    httpd.server_close()


def test_health_check_waits_until_healthy(health_server, ctx):
    out = DeployTools.health_check(ctx, f"{health_server}/slow", timeout_s=10, interval_s=0.05)
    assert out["healthy"] and out["status"] == 200 and out["attempts"] == 3
    out = DeployTools.health_check(ctx, f"{health_server}/ok", contains='"ok"', timeout_s=5)
    assert out["healthy"] and out["attempts"] == 1


def test_health_check_unhealthy_and_redirects_not_followed(health_server, ctx):
    out = DeployTools.health_check(ctx, f"{health_server}/ok", expect_status=204, timeout_s=1, interval_s=0.3)
    assert not out["healthy"] and out["status"] == 200
    out = DeployTools.health_check(ctx, f"{health_server}/redirect", timeout_s=2)
    assert out["healthy"] and out["status"] == 302           # counted as up, never followed
    down = DeployTools.health_check(ctx, "http://127.0.0.1:9/health", timeout_s=1, interval_s=0.2)
    assert not down["healthy"] and down["error"]


def test_health_check_only_local(ctx):
    for url in ("http://example.com/health", "ftp://localhost/x", "http://10.0.0.5:8000/", "http://u:p@localhost/"):
        with pytest.raises(ToolError):
            DeployTools.health_check(ctx, url)
