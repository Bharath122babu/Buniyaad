"""Agent definitions (Markdown with frontmatter) and their strict loader."""
from .loader import (BAYS, DEFS_DIR, ROLES, ROOMS, SYSTEM_DIR, TEAMS, TIERS, AgentDef, AgentDefError, load_agents,
                     parse_file, pods, roster, teams)

__all__ = ["BAYS", "DEFS_DIR", "ROLES", "ROOMS", "SYSTEM_DIR", "TEAMS", "TIERS", "AgentDef", "AgentDefError",
           "load_agents", "parse_file", "pods", "roster", "teams"]
