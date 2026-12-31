"""fs.write: create a file, or replace one the run has read and that has not changed since.

The write is atomic (temporary file in the same folder, fsync, rename) and keeps an existing file's
permission bits. Missing parent folders are created, each checked against the workspace rules.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..spec import Hints, ToolContext, ToolError, ToolSpec
from .state import sha256
from .textio import atomic_write, unified_diff

if TYPE_CHECKING:
    from . import FileTools

MAX_CONTENT = 5_000_000


def make_spec(tools: FileTools) -> ToolSpec:
    def handler(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        target, rel = tools.confined.resolve(args["path"])
        content: str = args["content"]
        data = content.encode("utf-8")
        if len(data) > MAX_CONTENT:
            raise ToolError(f"content is {len(data)} bytes; fs.write takes at most {MAX_CONTENT}")
        tools.check_fences(ctx, [rel])
        with tools.state.locked([rel]):
            if target.is_dir():
                raise ToolError(f"{rel} is a folder")
            existed = target.exists()
            old = b""
            if existed:
                if not target.is_file():
                    raise ToolError(f"{rel} is not a regular file")
                old = target.read_bytes()
                tools.state.check_fresh(ctx.run_id, rel, old, require_read=True)
            if existed and old == data:
                tools.state.record_read(ctx.run_id, rel, sha256(data))
                return {"path": rel, "created": False, "changed": False, "bytes": len(data),
                        "output": f"{rel} already has this content; nothing written."}
            created_dirs = [] if existed else tools.confined.make_parents(target)
            tools.state.snapshot(ctx.run_id, rel, old if existed else None)
            atomic_write(target, data)
            tools.state.record_read(ctx.run_id, rel, sha256(data))
        diff = unified_diff(rel, old.decode("utf-8", "replace"), content, created=not existed)
        result = {"path": rel, "created": not existed, "changed": True, "bytes": len(data),
                  "folders_created": [d.relative_to(tools.confined.root).as_posix() for d in created_dirs],
                  **diff, "output": f"{'Created' if not existed else 'Wrote'} {rel} ({len(data)} bytes)."}
        return tools.with_diagnostics(ctx, rel, result)

    return ToolSpec(
        name="fs.write", group="fs", tier="T1",
        description=("Write a whole file in the workspace (UTF-8). Creates the file and its folders if needed. "
                     "To overwrite an existing file you must have read it with fs.read in this run, and it must "
                     "not have changed since; prefer fs.edit or fs.apply_patch for changes to existing files."),
        input_schema={"type": "object", "additionalProperties": False, "required": ["path", "content"],
                      "properties": {"path": {"type": "string", "minLength": 1, "maxLength": 2048},
                                     "content": {"type": "string"}}},
        handler=handler,
        hints=Hints(read_only=False, destructive=True, idempotent=True, open_world=False),
        resources=lambda args: (tools.confined.resource_id(args.get("path")),),
    )
