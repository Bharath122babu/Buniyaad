"""Agent system settings, read once from the environment (see docs/BUILD_CONTRACT.md).

Invariants: the API key is never stored here (the provider reads it from the
environment itself), so printing or logging an `AgentConfig` cannot leak it.
With no variables set, everything is offline: the scripted provider, no
workspace, no web search, and no operators (so nobody may run code work).
"""
from __future__ import annotations

import os
import shlex
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_ALLOWED_HOSTS = ("127.0.0.1", "localhost", "::1")
# Read-only commands that may run without approval. Only git status, git diff and ruff check can ever be T1 (see
# tools/workspace.py); any other entry is accepted for compatibility but its runs always wait for approval.
DEFAULT_TERMINAL_ALLOW = "git status,git diff,ruff check"
DEFAULT_TEST_IMAGE = "python:3.11-slim"
TIERS = ("small", "cheap", "strong")


class ConfigError(ValueError):
    """A setting is present but unusable; raised at startup, never mid-goal."""


@dataclass(frozen=True)
class AgentConfig:
    provider: str = "scripted"
    llm_url: str | None = None
    models: dict[str, str | None] = field(default_factory=lambda: {t: None for t in TIERS})
    allowed_hosts: tuple[str, ...] = DEFAULT_ALLOWED_HOSTS
    tool_mode: str = "native"
    daily_tokens: int = 300_000
    workspace: Path | None = None
    terminal_allow: tuple[tuple[str, ...], ...] = tuple(
        tuple(shlex.split(p)) for p in DEFAULT_TERMINAL_ALLOW.split(","))
    web_search: str | None = None
    isolate_tests: bool = False           # approved Python test runs go to Docker (network none), never the host
    test_image: str = DEFAULT_TEST_IMAGE  # a local image; Docker never pulls it
    operators: tuple[str, ...] = ()       # founder ids allowed code work; "*" means any (never in production)

    @property
    def workspace_enabled(self) -> bool:
        return self.workspace is not None

    def is_operator(self, founder_id: str | None) -> bool:
        """May this founder use the workspace (code_task, project_review, workspace and terminal tools)?"""
        return bool(founder_id) and ("*" in self.operators or founder_id in self.operators)

    def code_allowed(self, founder_id: str | None) -> bool:
        return self.workspace_enabled and self.is_operator(founder_id)

    @property
    def web_search_enabled(self) -> bool:
        return self.web_search is not None

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "AgentConfig":
        e = os.environ if env is None else env
        tool_mode = e.get("FF_AGENT_TOOL_MODE", "native")
        if tool_mode not in ("native", "structured"):
            raise ConfigError("FF_AGENT_TOOL_MODE must be native or structured")
        try:
            daily = int(e.get("FF_AGENT_DAILY_TOKENS", "300000"))
        except ValueError as exc:
            raise ConfigError("FF_AGENT_DAILY_TOKENS must be a whole number") from exc
        if daily < 0:
            raise ConfigError("FF_AGENT_DAILY_TOKENS must not be negative")
        workspace = None
        if e.get("FF_AGENT_WORKSPACE"):
            workspace = Path(e["FF_AGENT_WORKSPACE"]).expanduser().resolve()
            if not workspace.is_dir():
                raise ConfigError("FF_AGENT_WORKSPACE must be an existing folder")
        hosts = tuple(h.strip().strip("[]").lower() for h in
                      e.get("FF_AGENT_ALLOWED_HOSTS", ",".join(DEFAULT_ALLOWED_HOSTS)).split(",") if h.strip())
        allow = tuple(tuple(shlex.split(p)) for p in e.get("FF_AGENT_TERMINAL_ALLOW", DEFAULT_TERMINAL_ALLOW).split(",")
                      if p.strip())
        isolate = e.get("FF_AGENT_ISOLATE_TESTS", "0").strip()
        if isolate not in ("0", "1", ""):
            raise ConfigError("FF_AGENT_ISOLATE_TESTS must be 0 or 1")
        operators = tuple(o.strip() for o in e.get("FF_AGENT_OPERATORS", "").split(",") if o.strip())
        if "*" in operators and e.get("FF_ENV", "development") == "production":
            raise ConfigError("FF_AGENT_OPERATORS=* (any founder may run code) is refused when FF_ENV=production; "
                              "list the founder ids instead")
        return cls(
            provider=e.get("FF_AGENT_PROVIDER", "scripted").strip() or "scripted",
            llm_url=(e.get("FF_AGENT_LLM_URL") or "").rstrip("/") or None,
            models={t: e.get(f"FF_AGENT_MODEL_{t.upper()}") or None for t in TIERS},
            allowed_hosts=hosts,
            tool_mode=tool_mode,
            daily_tokens=daily,
            workspace=workspace,
            terminal_allow=allow,
            web_search=e.get("FF_WEB_SEARCH_PROVIDER") or None,
            isolate_tests=isolate == "1",
            test_image=e.get("FF_AGENT_TEST_IMAGE") or DEFAULT_TEST_IMAGE,
            operators=operators,
        )
