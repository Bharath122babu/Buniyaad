"""Which terminal commands run at once and which need the founder's yes for that exact command.

The read-only shapes are v4's (``ff.agentsys.tools.workspace.read_only_argv``), so v4's terminal.run and
v5's agree: only ``git status``, ``git diff [--stat|--name-only|-U<n>] [paths]`` and ``ruff check
[--select=..|--output-format=..] [paths]``, each only while FF_AGENT_TERMINAL_ALLOW enables it. Those run
at once in v4's fixed safe form (no shell, clean environment, workspace root, no pager or external diff),
outside the session's shell, because an earlier approved command could have redefined ``git`` in it.

Everything else can run the project's code and needs approval of the exact command text, which then runs
in the session's persistent shell. A command that chains, pipes, redirects, substitutes or backgrounds
(``;``, ``&&``, ``||``, ``|``, backticks, ``$(``, ``>``, ``<``, ``&``, a newline) is never read-only, and the
approval says so.
"""
from __future__ import annotations

from dataclasses import dataclass

from ff.agentsys.config import AgentConfig
from ff.agentsys.tools.registry import ToolRefused
from ff.agentsys.tools.workspace import read_only_argv, split_command
from ff.tools.spec import ToolError
from sovereign.workspace import Workspace

#: Longest first, so "&&" is reported as "&&" rather than "&".
METACHARACTERS = ("&&", "||", "$(", ";", "|", "`", ">", "<", "&", "\n", "\r")
_NAMES = {"\n": "newline", "\r": "carriage return"}


def metacharacters(command: str) -> list[str]:
    found, rest = [], command
    for token in METACHARACTERS:
        if token in rest:
            found.append(_NAMES.get(token, token))
            rest = rest.replace(token, " ")
    return found


@dataclass(frozen=True)
class Decision:
    #: the fixed safe argv to run without the shell, or None when the command needs approval
    read_only: list[str] | None
    argv: list[str]
    chaining: list[str]


def classify(command: str, config: AgentConfig, workspace: Workspace) -> Decision:
    if "\x00" in command:
        raise ToolError("the command contains a NUL character")
    if not command.strip():
        raise ToolError("the command is empty")
    chaining = metacharacters(command)
    try:
        argv = split_command(command)
    except ToolRefused as e:
        if not chaining:   # a lone unbalanced quote would leave the shell waiting for more input
            raise ToolError(str(e)) from None
        argv = []          # e.g. a heredoc whose text has an apostrophe: the shell parses it, not shlex
    safe = None if chaining else read_only_argv(argv, config, workspace)
    return Decision(safe, argv, chaining)
