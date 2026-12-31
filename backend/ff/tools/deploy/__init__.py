"""Deploy tools for DevOps: build a Docker image, bring a Compose stack up or down on this computer, check its
configuration and probe a local health endpoint. There is no cloud deploy here.

Tiers: ``deploy.compose_config`` and ``deploy.health_check`` are T0 (they read); ``deploy.docker_build``,
``deploy.compose_up`` and ``deploy.compose_down`` are T2: they run the project's build steps and containers on
her computer, may download images and packages, and can delete data (``remove_volumes``), so each needs her yes
for that exact call, and the handlers refuse to run without ``ctx.approved``.

Rules:

- docker runs from an argument list with a timeout, in the workspace, with only the variables Docker needs
  (PATH, HOME, DOCKER_HOST, DOCKER_CONTEXT, DOCKER_CONFIG, the TLS settings); none of this app's keys reach
  Compose's variable interpolation or a container;
- the Dockerfile, build context and Compose file must be inside the workspace (the file tools' guard);
- build arguments whose names look like secrets are refused: build arguments stay readable in the image's
  history, so secrets belong in Compose ``secrets`` or a runtime environment file;
- ``compose_config`` runs ``docker compose config --no-interpolate`` and hides every environment and build
  argument value, so a value from the project's ``.env`` never reaches the model;
- ``health_check`` only reaches localhost, 127.0.0.1 or ::1, never through a proxy, and follows no redirect.

With Docker missing, or its daemon not running, the Docker tools fail with a ToolError that says which.
"""
from __future__ import annotations

import json
import re
import shutil
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ff.tools.fs.paths import Confined
from ff.tools.fs.truncate import ScratchSpace, truncate_output
from ff.tools.proc import Completed, base_env, run
from ff.tools.spec import Hints, NeedsApproval, ToolContext, ToolError, ToolSpec

BUILD_TIMEOUT = 1800
UP_TIMEOUT = 600
TIMEOUT = 120
COMPOSE_FILES = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml")
_TAG = re.compile(r"^[a-z0-9](?:[a-z0-9._/-]{0,126}[a-z0-9])?(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?$")
_SERVICE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}$")
_ARG = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_SECRETISH = re.compile(r"(?i)(pass|secret|token|key|credential|auth|private|otp|pin)")
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
DOCKER_ENV = ("PATH", "HOME", "LANG", "TMPDIR", "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG",
              "DOCKER_CERT_PATH", "DOCKER_TLS_VERIFY", "DOCKER_BUILDKIT", "BUILDKIT_PROGRESS",
              "XDG_RUNTIME_DIR", "SYSTEMROOT", "USERPROFILE", "PROGRAMDATA", "APPDATA", "LOCALAPPDATA")
READ = Hints(read_only=True, destructive=False, idempotent=True, open_world=False)
RUNS = Hints(read_only=False, destructive=True, idempotent=False, open_world=True)


def _tail(text: str, lines: int = 80) -> str:
    parts = text.rstrip().splitlines()
    return "\n".join(parts[-lines:])


class DeployTools:
    def __init__(self, root: str | Path, *, scratch: ScratchSpace | None = None, docker: str | None = None):
        self.confined = Confined(root)
        self.root = self.confined.root
        self.scratch = scratch
        self._docker = docker
        self._daemon_ok_at = 0.0

    # -- docker --------------------------------------------------------------------------------------
    def docker_path(self) -> str:
        exe = self._docker or shutil.which("docker")
        if not exe:
            raise ToolError("Docker is not installed on this computer (no 'docker' command), so nothing was built or "
                            "started")
        return exe

    def available(self) -> tuple[bool, str | None]:
        try:
            self.docker_path()
        except ToolError as e:
            return False, str(e)
        return True, None

    def _run(self, ctx: ToolContext, args: list[str], timeout: float = TIMEOUT, check: bool = True) -> Completed:
        done = run([self.docker_path(), *args], cwd=self.root, timeout=timeout, env=base_env(keep=DOCKER_ENV),
                   cancel=ctx.cancel, label="docker")
        if check and not done.ok:
            raise ToolError(f"docker {' '.join(args[:2])} failed (exit {done.exit_code}): "
                            f"{_tail(done.err() or done.out(), 30)[:3000]}")
        return done

    def ensure_daemon(self, ctx: ToolContext) -> None:
        if time.monotonic() - self._daemon_ok_at < 60:
            return
        done = self._run(ctx, ["version", "--format", "{{.Server.Version}}"], timeout=20, check=False)
        if not done.ok or not done.out().strip():
            raise ToolError("Docker is installed but its daemon is not reachable (is Docker running?); nothing was "
                            "built or started")
        self._daemon_ok_at = time.monotonic()

    def ensure_compose(self, ctx: ToolContext) -> None:
        if not self._run(ctx, ["compose", "version"], timeout=20, check=False).ok:
            raise ToolError("Docker Compose (the 'docker compose' plugin, v2) is not installed")

    def compose_file(self, raw: str | None) -> str:
        if raw:
            path, rel = self.confined.resolve(raw)
            if not path.is_file():
                raise ToolError(f"no Compose file at {rel}")
            return rel
        for name in COMPOSE_FILES:
            if (self.root / name).is_file():
                return self.confined.resolve(name)[1]
        raise ToolError(f"no Compose file in the workspace root ({', '.join(COMPOSE_FILES)}); pass file")

    def _services(self, services: list[str] | None) -> list[str]:
        out = []
        for name in services or []:
            if not _SERVICE.match(name):
                raise ToolError(f"{name!r} is not a Compose service name")
            out.append(name)
        return out

    # -- operations ----------------------------------------------------------------------------------
    def compose_config(self, ctx: ToolContext, file: str | None = None) -> dict[str, Any]:
        rel = self.compose_file(file)
        self.ensure_compose(ctx)
        done = self._run(ctx, ["compose", "-f", rel, "config", "--no-interpolate", "--format", "json"], check=False)
        if not done.ok:
            return {"file": rel, "valid": False, "error": _tail(done.err() or done.out(), 30)[:3000]}
        try:
            config = json.loads(done.out())
        except ValueError:
            raise ToolError("docker compose config did not answer with JSON") from None
        services = []
        for name, svc in sorted((config.get("services") or {}).items()):
            svc = svc or {}
            env = svc.get("environment") or {}
            build = svc.get("build")
            services.append({
                "name": name, "image": svc.get("image"),
                "build": ({"context": build.get("context"), "dockerfile": build.get("dockerfile"),
                           "args": sorted((build.get("args") or {}).keys())} if isinstance(build, dict) else build),
                "ports": [p if isinstance(p, str) else {k: p.get(k) for k in ("target", "published", "host_ip",
                                                                               "protocol") if p.get(k) is not None}
                          for p in svc.get("ports") or []],
                "depends_on": sorted((svc.get("depends_on") or {}).keys()) if isinstance(svc.get("depends_on"), dict)
                else list(svc.get("depends_on") or []),
                "environment": sorted(env.keys()) if isinstance(env, dict) else [str(e).split("=")[0] for e in env],
                "healthcheck": bool(svc.get("healthcheck")), "volumes": len(svc.get("volumes") or []),
            })
        return {"file": rel, "valid": True, "project": config.get("name"), "services": services,
                "volumes": sorted((config.get("volumes") or {}).keys()),
                "networks": sorted((config.get("networks") or {}).keys()),
                "note": "environment and build-argument values are hidden; only their names are shown"}

    def docker_build(self, ctx: ToolContext, tag: str, *, context: str = ".", dockerfile: str | None = None,
                     build_args: dict[str, str] | None = None, target: str | None = None, no_cache: bool = False,
                     pull: bool = False) -> dict[str, Any]:
        if not _TAG.match(tag):
            raise ToolError(f"{tag!r} is not an image tag like myapp:1.0 or acme/web:dev")
        ctx_path, ctx_rel = self.confined.resolve(context, directory=True)
        if not ctx_path.is_dir():
            raise ToolError(f"the build context {ctx_rel} is not a folder")
        df_raw = dockerfile or (f"{ctx_rel}/Dockerfile" if ctx_rel != "." else "Dockerfile")
        df_path, df_rel = self.confined.resolve(df_raw)
        if not df_path.is_file():
            raise ToolError(f"no Dockerfile at {df_rel}")
        args = []
        for key, value in sorted((build_args or {}).items()):
            if not _ARG.match(key):
                raise ToolError(f"{key!r} is not a build argument name")
            if _SECRETISH.search(key):
                raise ToolError(f"build argument {key} looks like a secret; build arguments stay readable in the "
                                "image's history, so pass secrets at run time instead")
            args += ["--build-arg", f"{key}={value}"]
        if target is not None and not _SERVICE.match(target):
            raise ToolError(f"{target!r} is not a build stage name")
        if not ctx.approved:
            raise NeedsApproval(
                f"Build the Docker image {tag}?",
                f"Context: {ctx_rel}\nDockerfile: {df_rel}\nTag: {tag}\n"
                f"Build arguments: {', '.join(sorted(build_args or {})) or 'none'}\n"
                f"{'Target stage: ' + target + chr(10) if target else ''}"
                "The Dockerfile's steps run on this computer inside Docker and may download base images and "
                "packages from the internet.", kind="docker_build", payload={"tag": tag, "dockerfile": df_rel})
        self.ensure_daemon(ctx)
        argv = ["build", "--progress=plain", "-t", tag, "-f", str(df_path), *args]
        if target:
            argv += ["--target", target]
        if no_cache:
            argv.append("--no-cache")
        if pull:
            argv.append("--pull")
        done = self._run(ctx, [*argv, str(ctx_path)], timeout=BUILD_TIMEOUT, check=False)
        log = (done.err() + done.out()).strip()
        out = truncate_output(log, self.scratch, ctx.run_id, "docker-build")
        if not done.ok:
            return {"built": False, "tag": tag, "exit_code": done.exit_code, "log_tail": _tail(log, 60),
                    "log": out["text"] if out["truncated"] else None, "spilled_to": out["spilled_to"]}
        image = self._run(ctx, ["image", "inspect", "--format", "{{.Id}}", tag], check=False).out().strip()
        return {"built": True, "tag": tag, "image_id": image or None, "seconds": round(done.seconds, 1),
                "log_tail": _tail(log, 30), "spilled_to": out["spilled_to"]}

    def compose_up(self, ctx: ToolContext, *, file: str | None = None, services: list[str] | None = None,
                   build: bool = True, wait_timeout: int = 120) -> dict[str, Any]:
        rel = self.compose_file(file)
        names = self._services(services)
        if not ctx.approved:
            summary = self.compose_config(ctx, rel)
            if not summary["valid"]:
                raise ToolError(f"the Compose file is not valid: {summary['error'][:1500]}")
            shown = [s for s in summary["services"] if not names or s["name"] in names]
            ports = [f"{s['name']}: {p}" for s in shown for p in s["ports"]]
            raise NeedsApproval(
                f"Start the Compose stack from {rel}?",
                f"File: {rel}\nServices: {', '.join(s['name'] for s in shown) or 'all'}\n"
                f"Published ports: {', '.join(map(str, ports)) or 'none'}\nBuild images first: "
                f"{'yes' if build else 'no'}\nThe containers run on this computer and may download images.",
                kind="compose_up", payload={"file": rel, "services": names, "build": build})
        self.ensure_compose(ctx)
        self.ensure_daemon(ctx)
        argv = ["compose", "-f", rel, "up", "--detach", "--wait", "--wait-timeout", str(wait_timeout)]
        if build:
            argv.append("--build")
        done = self._run(ctx, [*argv, *names], timeout=UP_TIMEOUT + wait_timeout, check=False)
        ps = self._run(ctx, ["compose", "-f", rel, "ps", "--format", "json"], check=False)
        containers = []
        for line in ps.out().splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            for item in row if isinstance(row, list) else [row]:
                containers.append({k: item.get(k) for k in ("Service", "Name", "State", "Health", "Publishers")})
        return {"started": done.ok, "file": rel, "exit_code": done.exit_code, "containers": containers,
                "log_tail": _tail(done.err() + done.out(), 40)}

    def compose_down(self, ctx: ToolContext, *, file: str | None = None, remove_volumes: bool = False) -> dict[str, Any]:
        rel = self.compose_file(file)
        if not ctx.approved:
            raise NeedsApproval(
                f"Stop the Compose stack from {rel}?",
                f"File: {rel}\nStops and removes the stack's containers and networks."
                + ("\nAlso DELETES its named volumes: the data in them (databases, uploads) is lost."
                   if remove_volumes else "\nVolumes (data) are kept."),
                kind="compose_down", payload={"file": rel, "remove_volumes": remove_volumes})
        self.ensure_compose(ctx)
        self.ensure_daemon(ctx)
        argv = ["compose", "-f", rel, "down", "--remove-orphans"] + (["--volumes"] if remove_volumes else [])
        done = self._run(ctx, argv, check=False)
        return {"stopped": done.ok, "file": rel, "volumes_removed": remove_volumes and done.ok,
                "exit_code": done.exit_code, "log_tail": _tail(done.err() + done.out(), 30)}

    @staticmethod
    def health_check(ctx: ToolContext, url: str, *, expect_status: int | None = None, contains: str | None = None,
                     timeout_s: float = 30, interval_s: float = 1.0) -> dict[str, Any]:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if parts.scheme not in ("http", "https") or host not in _LOCAL_HOSTS:
            raise ToolError("health_check reaches only http(s)://localhost, 127.0.0.1 or [::1] on this computer")
        if parts.username or parts.password:
            raise ToolError("URLs with credentials are refused")

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args: Any, **kwargs: Any) -> None:
                return None

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        started = time.monotonic()
        attempts = 0
        last: dict[str, Any] = {}
        while True:
            attempts += 1
            try:
                with opener.open(urllib.request.Request(url, headers={"User-Agent": "FoundersFactory-health"}),
                                 timeout=min(10.0, max(1.0, timeout_s))) as resp:
                    status, body = resp.status, resp.read(4096)
            except urllib.error.HTTPError as e:
                status, body = e.code, e.read(4096) if e.fp else b""
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                status, body = None, b""
                last = {"error": f"{type(getattr(e, 'reason', e)).__name__}: {getattr(e, 'reason', e)}"[:300]}
            if status is not None:
                text = body.decode("utf-8", "replace")
                good = (status == expect_status) if expect_status else 200 <= status < 400
                if contains is not None:
                    good = good and contains in text
                last = {"status": status, "body": text[:500]}
                if good:
                    return {"healthy": True, "url": url, "status": status, "attempts": attempts,
                            "elapsed_s": round(time.monotonic() - started, 2), "body_snippet": text[:500]}
            if time.monotonic() - started + interval_s > timeout_s or ctx.cancel.wait(interval_s):
                return {"healthy": False, "url": url, "status": last.get("status"), "attempts": attempts,
                        "elapsed_s": round(time.monotonic() - started, 2), "body_snippet": last.get("body", ""),
                        "error": last.get("error")}

    # -- tools ---------------------------------------------------------------------------------------
    def specs(self) -> list[ToolSpec]:
        file = {"type": "string", "minLength": 1, "maxLength": 2048,
                "description": "Compose file (default compose.yaml / docker-compose.yml in the workspace root)."}
        services = {"type": "array", "maxItems": 30, "items": {"type": "string", "minLength": 1, "maxLength": 63}}
        lease = ("docker:local",)
        return [
            ToolSpec("deploy.compose_config", "deploy", "T0",
                     "Check a Compose file: whether it is valid, and its services with image or build, published "
                     "ports, dependencies, health checks and the names (not values) of their environment variables.",
                     {"type": "object", "additionalProperties": False, "properties": {"file": file}},
                     lambda ctx, a: self.compose_config(ctx, a.get("file")), READ),
            ToolSpec("deploy.health_check", "deploy", "T0",
                     "Probe a health URL on this computer (http://localhost:PORT/path) until it answers 2xx/3xx "
                     "(or expect_status, and contains when given) or timeout_s passes (default 30).",
                     {"type": "object", "additionalProperties": False, "required": ["url"], "properties": {
                         "url": {"type": "string", "minLength": 10, "maxLength": 500},
                         "expect_status": {"type": "integer", "minimum": 100, "maximum": 599},
                         "contains": {"type": "string", "minLength": 1, "maxLength": 200},
                         "timeout_s": {"type": "number", "minimum": 1, "maximum": 120}}},
                     lambda ctx, a: self.health_check(ctx, a["url"], expect_status=a.get("expect_status"),
                                                      contains=a.get("contains"), timeout_s=a.get("timeout_s", 30)),
                     READ),
            ToolSpec("deploy.docker_build", "deploy", "T2",
                     "Build a Docker image from a Dockerfile in the workspace and tag it. The founder approves each "
                     "build. Never pass secrets as build_args (they stay in the image); names that look like secrets "
                     "are refused.",
                     {"type": "object", "additionalProperties": False, "required": ["tag"], "properties": {
                         "tag": {"type": "string", "minLength": 1, "maxLength": 256},
                         "context": {"type": "string", "minLength": 1, "maxLength": 2048},
                         "dockerfile": {"type": "string", "minLength": 1, "maxLength": 2048},
                         "build_args": {"type": "object", "maxProperties": 30,
                                        "additionalProperties": {"type": "string", "maxLength": 500}},
                         "target": {"type": "string", "minLength": 1, "maxLength": 63},
                         "no_cache": {"type": "boolean"}, "pull": {"type": "boolean"}}},
                     lambda ctx, a: self.docker_build(ctx, a["tag"], context=a.get("context", "."),
                                                      dockerfile=a.get("dockerfile"), build_args=a.get("build_args"),
                                                      target=a.get("target"), no_cache=a.get("no_cache", False),
                                                      pull=a.get("pull", False)), RUNS, lease),
            ToolSpec("deploy.compose_up", "deploy", "T2",
                     "Start the Compose stack on this computer in the background (optionally only some services, "
                     "building images first by default) and wait until its health checks pass. The founder "
                     "approves it first, seeing the services and published ports.",
                     {"type": "object", "additionalProperties": False, "properties": {
                         "file": file, "services": services, "build": {"type": "boolean"},
                         "wait_timeout": {"type": "integer", "minimum": 10, "maximum": 600}}},
                     lambda ctx, a: self.compose_up(ctx, file=a.get("file"), services=a.get("services"),
                                                    build=a.get("build", True), wait_timeout=a.get("wait_timeout", 120)),
                     RUNS, lease),
            ToolSpec("deploy.compose_down", "deploy", "T2",
                     "Stop and remove the Compose stack's containers and networks. remove_volumes also deletes its "
                     "named volumes (their data is lost). The founder approves it first.",
                     {"type": "object", "additionalProperties": False, "properties": {
                         "file": file, "remove_volumes": {"type": "boolean"}}},
                     lambda ctx, a: self.compose_down(ctx, file=a.get("file"),
                                                      remove_volumes=a.get("remove_volumes", False)), RUNS, lease),
        ]


def tools(root: str | Path, **kwargs: Any) -> list[ToolSpec]:
    return DeployTools(root, **kwargs).specs()


__all__ = ["DeployTools", "tools"]
