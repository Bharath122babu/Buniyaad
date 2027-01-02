"""Local, opt-in text providers for the launch coach."""

import json
import os
import shutil
import sqlite3
import ssl
import subprocess
import tempfile
from pathlib import Path

from ..agentsys import ledger
from ..agentsys.providers import ChatResult, ProviderError


COMMANDS = {
    "claude": (
        "claude", "--print", "--output-format", "json", "--max-turns", "1",
        "--tools", "", "--strict-mcp-config", "--setting-sources", "",
        "--no-session-persistence",
    ),
    "codex": (
        "codex", "exec", "--json", "--ephemeral", "--skip-git-repo-check",
        "--sandbox", "read-only", "--ignore-user-config", "--web-search", "disabled",
        "--disable", "shell_tool", "--disable", "unified_exec", "--disable", "apps",
        "-c", "approval_policy=never", "-",
    ),
}


def enabled_plugins():
    """Only explicitly enabled, installed executables are available to the UI."""
    enabled = {v.strip() for v in os.getenv("FF_PLAN_PLUGINS", "").split(",")}
    return {
        name: CliProvider(name, path)
        for name in COMMANDS
        if name in enabled and (path := shutil.which(name))
        and Path(path).suffix.lower() not in {".bat", ".cmd"}
    }


def parse_claude(output):
    result = json.loads(output)
    if result.get("is_error") or result.get("subtype") != "success":
        raise ProviderError("Claude Code could not complete the draft.")
    usage = result["usage"]
    cached = usage.get("cache_read_input_tokens", 0)
    # Claude reports uncached input, cache writes and cache reads separately.
    tokens = usage["input_tokens"] + usage.get("cache_creation_input_tokens", 0) + cached
    return result["result"], tokens, usage["output_tokens"], cached, None


def parse_codex(output):
    message = usage = None
    for line in output.splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        if event["type"] in ("error", "turn.failed"):
            raise ProviderError("Codex could not complete the draft.")
        if event["type"] in ("item.started", "item.completed"):
            item = event["item"]
            if item["type"] == "agent_message" and event["type"] == "item.completed":
                message = item["text"]
            elif item["type"] not in ("reasoning", "agent_message"):
                raise ProviderError("Unexpected Codex tool activity.")
        if event["type"] == "turn.completed":
            usage = event["usage"]
    if usage is None:
        raise ProviderError("Codex did not finish the draft.")
    return (message, usage["input_tokens"], usage["output_tokens"],
            usage.get("cached_input_tokens"), usage.get("reasoning_output_tokens"))


class ClaudeSetupError(ProviderError):
    """Safe to show to the founder without exposing CLI output or credentials."""


def _claude_environment(env):
    for key in ("CLAUDE_CODE_CERT_STORE", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY",
                "https_proxy", "http_proxy", "no_proxy"):
        if key in os.environ:
            env[key] = os.environ[key]
    bundle = os.getenv("FF_CLAUDE_CA_BUNDLE") or env.get("NODE_EXTRA_CA_CERTS")
    if not bundle:
        return
    try:
        path = Path(bundle).expanduser().resolve(strict=True)
        ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cafile=str(path))
    except (OSError, ValueError, RuntimeError):
        raise ClaudeSetupError(
            "Claude Code needs a readable PEM certificate bundle. Check FF_CLAUDE_CA_BUNDLE."
        ) from None
    # Resolve before switching to the isolated working directory.
    env["NODE_EXTRA_CA_CERTS"] = str(path)


def _run(command, prompt):
    # Keep the project, its instructions and its credentials out of the CLI workspace.
    allowed = {
        "PATH", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "SYSTEMROOT",
        "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "LANG", "LC_ALL",
        "CODEX_HOME", "CLAUDE_CONFIG_DIR", "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN",
        "OPENAI_API_KEY", "CODEX_API_KEY", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
        "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "SSL_CERT_DIR",
    }
    env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
    is_claude = Path(command[0]).stem.lower() == "claude"
    if is_claude:
        _claude_environment(env)
        if os.getenv("FF_CLAUDE_FREELLM") == "1":
            key = os.getenv("FREELLMAPI_API_KEY")
            if not key:
                raise ClaudeSetupError("FreeLLMAPI requires FREELLMAPI_API_KEY.")
            env.pop("ANTHROPIC_API_KEY", None)
            env.update(
                ANTHROPIC_BASE_URL="http://127.0.0.1:31415",
                ANTHROPIC_AUTH_TOKEN=key,
                ANTHROPIC_MODEL="openrouter:nvidia/nemotron-3.5-super-vl:free",
                CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
            )
    with tempfile.TemporaryDirectory(prefix="buniyaad-draft-") as cwd:
        proc = subprocess.run(
            command, input=prompt.encode("utf-8"), cwd=cwd, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90,
            shell=False, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    if is_claude and proc.returncode:
        diagnostic = (proc.stdout + proc.stderr).lower()
        if any(marker in diagnostic for marker in (
            b"self-signed certificate", b"self_signed_cert_in_chain",
            b"unable_to_verify_leaf_signature", b"unable to verify the first certificate",
            b"unable to get local issuer certificate", b"certificate verify failed",
        )):
            raise ClaudeSetupError(
                "Claude Code could not verify the network certificate. Ask your administrator "
                "for a trusted CA bundle and set FF_CLAUDE_CA_BUNDLE."
            )
        if b"credit balance is too low" in diagnostic:
            raise ClaudeSetupError(
                "Claude Code reports insufficient API credit. Check the Anthropic account "
                "used by the CLI or choose another provider."
            )
    proc.check_returncode()
    return proc.stdout.decode("utf-8")


class CliProvider:
    def __init__(self, name, executable):
        self.name = name
        self.command = (str(Path(executable).resolve()), *COMMANDS[name][1:])

    def model_for(self, tier):
        return {"claude": "Claude Code", "codex": "Codex"}[self.name]

    def complete(self, *, messages, tools, tier, max_tokens, agent):
        if tools or [m["role"] for m in messages] != ["system", "user"]:
            raise ProviderError("Only text drafting is supported.")
        prompt = messages[0]["content"] + "\n\nBusiness data (JSON):\n" + json.dumps(
            messages[1]["content"], ensure_ascii=False
        )
        parser = parse_claude if self.name == "claude" else parse_codex
        try:
            meter = ledger.Ledger()
            role = ledger.agent_name.set(agent)
            try:
                reservation = meter.reserve(
                    len(prompt.encode("utf-8")) + 512 + max_tokens, self.name, "chat"
                )
            finally:
                ledger.agent_name.reset(role)
            text, incoming, outgoing, cached, reasoning = parser(_run(self.command, prompt))
            if not all(type(n) is int and 0 <= n < 2**60 for n in (incoming, outgoing)):
                raise ValueError("Invalid usage")
            meter.reconcile(reservation, {
                "prompt_tokens": incoming, "completion_tokens": outgoing,
                "prompt_tokens_details": {"cached_tokens": cached},
                "completion_tokens_details": {"reasoning_tokens": reasoning},
            })
            if not isinstance(text, str) or not text.strip() or outgoing >= max_tokens:
                raise ProviderError("No usable draft.")
            return ChatResult(content=text, tokens_in=incoming, tokens_out=outgoing,
                              cached_tokens=cached)
        except (OSError, subprocess.SubprocessError, sqlite3.Error, ValueError,
                TypeError, KeyError, AttributeError, OverflowError):
            raise ProviderError("Local drafting failed. Check your CLI sign-in and usage limits.") from None
