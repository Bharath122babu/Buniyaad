"""The v1.01 tool catalogue: every tool group by name, and one builder for the tools added in v1.01.

``TOOL_GROUPS`` names every tool an agent can be granted, by the groups of docs/V1_01_PLAN.md section 5: the v5
tools that already exist (``V5_GROUPS``: files, terminal, browser, computer use, web, the business hand-off) and
the ones v1.01 adds (``V101_GROUPS``, built here; ``V101_TOOLS`` is the set of their names). The runtime grants tools per agent from these names;
docs/V1_01_TOOLS.md has the table of tiers, inputs, outputs, costs and who gets what.

Usage (the runtime passes the devices it already has, so file state and terminal sessions are shared)::

    v101 = V101Tools(root=workspace, files=hub.files, terminals=hub.terminals, comms=my_comms_port,
                     agent_names=[...])
    specs = v101.specs()                 # list[ToolSpec]
    available = v101.availability()      # {tool name: () -> (ok, reason)} for the registry's availability
    ...
    v101.close()                         # stops the language servers

    build_v101_tools(root=..., ...)      # the same specs in one call

Groups need what they work on: the workspace tools (git, repo map, editor features, tests, deploy, documents,
OCR) need ``root``; the comms tools need a ``comms`` port (the runtime's mailbox), and are left out without one;
``phone.notify`` uses ``notifier`` or the FF_NOTIFY_* settings. The web search cache is not a tool: pass
:func:`search_adapter` to the device hub as its search adapter (see ff.tools.web.cache).
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ff.tools.spec import ToolSpec

#: The v5 tools that already exist, by plan group.
V5_GROUPS: dict[str, list[str]] = {
    "files": ["fs.read", "fs.glob", "fs.grep", "fs.write", "fs.edit", "fs.apply_patch", "code.diff"],
    "editor": ["editor.open", "editor.diff", "editor.diagnostics"],
    "terminal": ["terminal.open", "terminal.run", "terminal.read", "terminal.list", "terminal.close"],
    "browser": ["browser.navigate", "browser.back", "browser.snapshot", "browser.find", "browser.extract",
                "browser.click", "browser.type", "browser.select", "browser.press", "browser.scroll",
                "browser.wait", "browser.tabs", "browser.screenshot", "browser.upload", "browser.dialog"],
    "computer": ["computer.screenshot", "computer.zoom", "computer.cursor", "computer.elements", "computer.click",
                 "computer.drag", "computer.move", "computer.scroll", "computer.type", "computer.key",
                 "computer.hold_key", "computer.wait", "computer.open_app"],
    "web": ["web.search", "web.fetch"],
    "business": ["business.goal", "business.goal_status", "sales.summary", "marketing.capacity", "operations.fulfillment", "finance.collections"],
}
#: The tools v1.01 adds (built by V101Tools), by plan group.
V101_GROUPS: dict[str, list[str]] = {
    "files": ["repo.map"],
    "git": ["git.status", "git.diff", "git.log", "git.blame", "git.show", "git.branch", "git.add", "git.commit",
            "git.stash", "git.revert", "git.restore", "git.push", "git.open_pr"],
    "editor": ["editor.definition", "editor.references", "editor.hover", "editor.document_symbols",
               "editor.workspace_symbols", "editor.rename", "editor.format", "editor.code_actions",
               "editor.apply_code_action", "editor.run_task"],
    "tests": ["tests.run"],
    "deploy": ["deploy.compose_config", "deploy.health_check", "deploy.docker_build", "deploy.compose_up",
               "deploy.compose_down"],
    "documents": ["docs.read", "docs.write_report"],
    "images": ["ocr.image"],
    "comms": ["comms.send_message", "comms.drop_report", "comms.ask_founder", "comms.update_goal"],
    "phone": ["phone.notify"],
}
_ORDER = ("files", "git", "editor", "terminal", "tests", "deploy", "browser", "computer", "web", "documents",
          "images", "business", "comms", "phone")
#: Every tool an agent can be granted, by group (v5 tools first, then v1.01's).
TOOL_GROUPS: dict[str, list[str]] = {g: V5_GROUPS.get(g, []) + V101_GROUPS.get(g, []) for g in _ORDER}
V101_TOOLS: frozenset[str] = frozenset(n for names in V101_GROUPS.values() for n in names)

#: Read-only subsets, for agents that may look but not change (the Verifier's git, for one).
READ_ONLY: dict[str, list[str]] = {
    "git": ["git.status", "git.diff", "git.log", "git.blame", "git.show"],
    "editor": ["editor.diagnostics", "editor.definition", "editor.references", "editor.hover",
               "editor.document_symbols", "editor.workspace_symbols", "editor.code_actions"],
    "deploy": ["deploy.compose_config", "deploy.health_check"],
}

Availability = Callable[[], tuple[bool, "str | None"]]


def group_of(tool: str) -> str | None:
    for group, names in TOOL_GROUPS.items():
        if tool in names:
            return group
    return None


def search_adapter(env: Mapping[str, str] | None = None, cache_path: str | Path | None = None) -> Any:
    """The configured web search adapter behind the 24-hour cache (None when search is off)."""
    from ff.tools.web.cache import cached_adapter_from_env
    return cached_adapter_from_env(env, cache_path)


class V101Tools:
    def __init__(self, *, root: str | Path | None = None, files: Any = None, terminals: Any = None,
                 comms: Any = None, agent_names: list[str] | None = None, notifier: Any = None,
                 git_author: tuple[str, str] | None = None, git_remote: str | None = None,
                 lsp_servers: Mapping[str, list[str]] | None = None, repomap_cache: str | Path | None = None,
                 docker: str | None = None, env: Mapping[str, str] | None = None):
        from ff.tools.phone import Notifier
        self._specs: list[ToolSpec] = []
        #: The workspace's git and deploy tool objects (the runtime's checkpoints and rollback use them); None
        #: without a workspace.
        self.git: Any = None
        self.deploy: Any = None
        self._available: dict[str, Availability] = {}
        self._closers: list[Callable[[], None]] = []
        self.notifier = notifier if notifier is not None else Notifier.from_env(env)
        if root is not None:
            self._workspace(Path(root), files, terminals, git_author, git_remote, lsp_servers, repomap_cache,
                            docker, env)
        if comms is not None:
            from ff.tools import comms as comms_tools
            self._specs += comms_tools.specs(comms, agent_names=agent_names)
        self._specs += self.notifier.specs()
        self._available["phone.notify"] = self.notifier.available

    def _workspace(self, root: Path, files: Any, terminals: Any, git_author: tuple[str, str] | None,
                   git_remote: str | None, lsp_servers: Mapping[str, list[str]] | None,
                   repomap_cache: str | Path | None, docker: str | None, env: Mapping[str, str] | None) -> None:
        from ff.agentsys.config import AgentConfig
        from ff.devices.editor.language import LanguageTools
        from ff.devices.terminal import SessionManager
        from ff.tools.deploy import DeployTools
        from ff.tools.docs import DocTools
        from ff.tools.fs import FileTools
        from ff.tools.git import GitTools
        from ff.tools.ocr import OcrTools
        from ff.tools.repomap import RepoMap
        from ff.tools.testing import TestTools

        files = files if files is not None else FileTools(root)
        scratch = files.state.scratch
        if terminals is None:
            terminals = SessionManager(root, config=AgentConfig.from_env(dict(env) if env is not None else None),
                                       scratch=scratch)
            self._closers.append(terminals.close_all)
        git = GitTools(root, scratch=scratch, state=files.state, author=git_author, remote=git_remote, env=env)
        language = LanguageTools(root, files, terminals=terminals, servers=lsp_servers)
        self._closers.append(language.close)
        deploy = DeployTools(root, scratch=scratch, docker=docker)
        self.git, self.deploy = git, deploy
        docs = DocTools(root, state=files.state)
        ocr = OcrTools(root, scratch=scratch)
        groups = [RepoMap(root, cache_path=repomap_cache).specs(), git.specs(), language.specs(),
                  TestTools(root, terminals=terminals, scratch=scratch).specs(), deploy.specs(), docs.specs(),
                  ocr.specs()]
        for specs in groups:
            self._specs += specs
        for name in TOOL_GROUPS["git"]:
            self._available[name] = git.available
        for name in ("deploy.compose_config", "deploy.docker_build", "deploy.compose_up", "deploy.compose_down"):
            self._available[name] = deploy.available
        self._available["ocr.image"] = ocr.available

    def specs(self) -> list[ToolSpec]:
        return list(self._specs)

    def availability(self) -> dict[str, Availability]:
        """For each tool whose device can be missing: () -> (available, reason). Others are always available
        (their calls still fail with a clear ToolError when, say, no language server is installed)."""
        return dict(self._available)

    def close(self) -> None:
        for close in self._closers:
            try:
                close()
            except Exception:   # noqa: BLE001, S110 - one failing close must not keep the others open
                pass


def build_v101_tools(**deps: Any) -> list[ToolSpec]:
    """The v1.01 tools for the given devices (see :class:`V101Tools` for the keyword arguments)."""
    return V101Tools(**deps).specs()


__all__ = ["READ_ONLY", "TOOL_GROUPS", "V5_GROUPS", "V101_GROUPS", "V101_TOOLS", "V101Tools", "build_v101_tools", "group_of", "search_adapter"]
