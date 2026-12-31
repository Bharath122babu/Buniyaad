"""fs.edit: replace one span of a file (or every exact occurrence) using the OpenCode replacer chain.

As in OpenCode's edit tool: the file's line ending (CRLF if it has any CRLF) is applied to both strings,
a UTF-8 BOM is kept, ``old_string`` "" creates a file that does not exist yet, and identical strings are
refused. A file the run has read must not have changed since that read.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..spec import Hints, ToolContext, ToolError, ToolSpec
from .replacers import EMPTY_OLD, IDENTICAL, ReplaceError, replace
from .state import sha256
from .textio import (
    atomic_write,
    detect_ending,
    join_bom,
    read_text,
    split_bom,
    to_ending,
    unified_diff,
)

if TYPE_CHECKING:
    from . import FileTools


def make_spec(tools: FileTools) -> ToolSpec:
    def handler(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        target, rel = tools.confined.resolve(args["path"])
        old_string: str = args["old_string"]
        new_string: str = args["new_string"]
        replace_all = bool(args.get("replace_all", False))
        if old_string == new_string:
            raise ToolError(IDENTICAL)
        tools.check_fences(ctx, [rel])
        with tools.state.locked([rel]):
            if old_string == "":
                if target.exists():
                    raise ToolError(EMPTY_OLD)
                new_text, bom = split_bom(new_string)
                data = join_bom(new_text, bom).encode("utf-8")
                created_dirs = tools.confined.make_parents(target)
                tools.state.snapshot(ctx.run_id, rel, None)
                atomic_write(target, data)
                tools.state.record_read(ctx.run_id, rel, sha256(data))
                result = {"path": rel, "created": True, "replacements": 1, "matched_by": "new_file",
                          "folders_created": [d.relative_to(tools.confined.root).as_posix() for d in created_dirs],
                          **unified_diff(rel, "", new_text, created=True), "output": f"Created {rel}."}
                return tools.with_diagnostics(ctx, rel, result)
            if not target.exists():
                raise ToolError(f"File {rel} not found")
            if target.is_dir():
                raise ToolError(f"Path is a directory, not a file: {rel}")
            original, text = read_text(target, rel)
            tools.state.check_fresh(ctx.run_id, rel, original, require_read=False)
            content, bom = split_bom(text)
            ending = detect_ending(content)
            old = to_ending(old_string, ending)
            new = to_ending(new_string, ending)
            try:
                updated, matched_by, count = replace(content, old, new, replace_all)
            except ReplaceError as e:
                raise ToolError(str(e)) from None
            new_body, new_bom = split_bom(updated)
            data = join_bom(new_body, bom or new_bom).encode("utf-8")
            tools.state.snapshot(ctx.run_id, rel, original)
            atomic_write(target, data)
            tools.state.record_read(ctx.run_id, rel, sha256(data))
        result = {"path": rel, "created": False, "replacements": count, "matched_by": matched_by,
                  **unified_diff(rel, content, new_body),
                  "output": "Edit applied successfully." + ("" if matched_by == "simple" else
                                                            f" (matched by the {matched_by} replacer)")}
        return tools.with_diagnostics(ctx, rel, result)

    return ToolSpec(
        name="fs.edit", group="fs", tier="T1",
        description=("Replace text in a workspace file. old_string must identify one span of the file (include "
                     "enough surrounding lines to make it unique) and new_string must differ from it; "
                     "replace_all=true replaces every occurrence. Small differences in indentation, trailing "
                     "whitespace and escaping are tolerated, but a span that matches more than once is refused. "
                     "An empty old_string creates a new file with new_string as its content."),
        input_schema={"type": "object", "additionalProperties": False,
                      "required": ["path", "old_string", "new_string"],
                      "properties": {"path": {"type": "string", "minLength": 1, "maxLength": 2048},
                                     "old_string": {"type": "string"},
                                     "new_string": {"type": "string"},
                                     "replace_all": {"type": "boolean"}}},
        handler=handler,
        hints=Hints(read_only=False, destructive=True, idempotent=False, open_world=False),
        resources=lambda args: (tools.confined.resource_id(args.get("path")),),
    )
