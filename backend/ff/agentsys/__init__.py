"""Founders Factory v4 agent system (see docs/BUILD_CONTRACT.md)."""
from .config import AgentConfig, ConfigError
from .orchestrator import Orchestrator
from .providers import ChatProvider, ChatResult, OpenAICompatProvider, ScriptedProvider, ToolCall

__all__ = ["AgentConfig", "ChatProvider", "ChatResult", "ConfigError", "OpenAICompatProvider", "Orchestrator",
           "ScriptedProvider", "ToolCall"]
