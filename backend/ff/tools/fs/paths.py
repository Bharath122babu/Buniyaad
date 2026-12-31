"""Workspace confinement for the file tools, on SOVEREIGN's ``Workspace.path`` rules.

Every path a tool touches goes through :meth:`Confined.resolve`: it must be inside the workspace root,
name no parent (``..``), pass through no symlink or junction, and contain no dot-directory, skipped folder
(``.git``, ``node_modules``, ``.venv``...) or secret (``.env``, ``id_rsa``, ``credentials.json``...).
The only path outside the workspace a tool may read is a file in the current run's scratch folder
(spilled output), and only ``fs.read`` does that.
"""
from __future__ import annotations

import posixpath
from pathlib import Path

from sovereign.runtime import RuntimeFault
from sovereign.workspace import Workspace

from ..spec import ToolError


class Confined:
    def __init__(self, root: str | Path):
        try:
            self.workspace = Workspace(root)
        except (OSError, ValueError) as e:
            raise ValueError(f"workspace root {root!r} is not a folder: {e}") from None
        self.root: Path = self.workspace.root

    def resolve(self, raw: str, *, directory: bool = False) -> tuple[Path, str]:
        """(absolute path, workspace-relative posix path) for ``raw``, or ToolError naming the rule it broke.

        ``directory=True`` also accepts the workspace root itself ("." or "")."""
        if directory and raw in ("", "."):
            return self.root, "."
        try:
            target = self.workspace.path(raw, directory=directory)
        except RuntimeFault as e:
            raise ToolError(f"{raw}: {e} (paths must stay inside the workspace, with no dot-folders, "
                            "secrets or symlinks)") from None
        rel = target.relative_to(self.root).as_posix()
        return target, rel or "."

    def make_parents(self, target: Path) -> list[Path]:
        """Create the missing parent folders of ``target`` (each checked by the rules); returns those created."""
        missing = []
        node = target.parent
        while node != self.root and not node.exists():
            missing.append(node)
            node = node.parent
        created = []
        for folder in reversed(missing):
            self.resolve(folder.relative_to(self.root).as_posix(), directory=True)
            folder.mkdir()
            created.append(folder)
        if created:   # re-check the final target now that its parents exist
            self.resolve(target.relative_to(self.root).as_posix())
        return created

    def resource_id(self, raw: object) -> str:
        """``file:<relpath>`` for a lease, computed without touching the disk and never raising.

        The handler validates the path itself; an invalid path still gets a stable id."""
        if not isinstance(raw, str):
            return "file:?"
        name = raw.replace("\\", "/")
        root = self.root.as_posix()
        if name == root:
            name = "."
        elif name.startswith(root + "/"):
            name = name[len(root) + 1:]
        name = posixpath.normpath(name) if name else "."
        return f"file:{name}"
