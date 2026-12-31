"""Tool families of the agent system and the default registry."""
from __future__ import annotations

from . import business, core, finance, messages, web, workspace
from .registry import (ApprovalSpec, Registry, TierError, ToolContext, ToolDef, ToolError, ToolRefused, ToolResult,
                       obj)


def default_registry() -> Registry:
    return Registry([*core.TOOLS, *business.TOOLS, *finance.TOOLS, *messages.TOOLS, *web.TOOLS, *workspace.TOOLS])


__all__ = ["ApprovalSpec", "Registry", "TierError", "ToolContext", "ToolDef", "ToolError", "ToolRefused",
           "ToolResult", "default_registry", "obj"]
