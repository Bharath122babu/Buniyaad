"""fs.apply_patch: apply a Codex-format patch to several files, all or nothing.

Every hunk is parsed, every path checked against the workspace rules and every new content computed in
memory before anything is written (hunks apply in order, so two hunks on one file see each other). The
commit then writes each file through a temporary file and a rename; if any step fails, the files already
changed are restored from the bytes read at the start and created files and folders are removed, so the
workspace is left as it was. (A host file system cannot make several renames one crash-atomic step: a
power cut mid-commit can still leave some files changed.)
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..spec import Hints, ToolContext, ToolError, ToolSpec
from .patch_format import (
    AddFile,
    DeleteFile,
    PatchError,
    UpdateFile,
    apply_chunks,
    parse_patch,
)
from .state import sha256
from .textio import atomic_write, join_bom, read_text, split_bom, unified_diff

if TYPE_CHECKING:
    from . import FileTools

MAX_FILES = 50


@dataclass
class _File:
    rel: str
    path: Path
    original: bytes | None        # bytes on disk before the patch (None: did not exist)
    final: bytes | None = None    # bytes after the patch (None: deleted or never created)
    text: str | None = None       # current text while hunks are applied (None: absent)
    bom: bool = False


def _paths(hunks) -> list[str]:
    out = []
    for h in hunks:
        out.append(h.path)
        if isinstance(h, UpdateFile) and h.move_path:
            out.append(h.move_path)
    return out


def _resources(tools: FileTools, args: dict[str, Any]) -> tuple[str, ...]:
    try:
        hunks = parse_patch(args.get("patch", ""))
    except PatchError:
        return ()
    return tuple(sorted({tools.confined.resource_id(p) for p in _paths(hunks)}))


def _stage(tools: FileTools, ctx: ToolContext, hunks) -> tuple[dict[str, _File], list[str]]:
    files: dict[str, _File] = {}
    summary: list[str] = []

    def load(raw: str) -> _File:
        path, rel = tools.confined.resolve(raw)
        if rel not in files:
            if path.is_dir():
                raise ToolError(f"{rel} is a folder")
            if path.exists():
                if not path.is_file():
                    raise ToolError(f"{rel} is not a regular file")
                original, text = read_text(path, rel)
                tools.state.check_fresh(ctx.run_id, rel, original, require_read=False)
                body, bom = split_bom(text)
                files[rel] = _File(rel, path, original, text=body, bom=bom)
            else:
                files[rel] = _File(rel, path, None)
        return files[rel]

    for hunk in hunks:
        if isinstance(hunk, AddFile):
            f = load(hunk.path)
            if f.text is not None:
                raise ToolError(f"Cannot add {f.rel}: it already exists (use *** Update File to change it)")
            f.text, f.bom = split_bom(hunk.contents)
            summary.append(f"A {f.rel}")
        elif isinstance(hunk, DeleteFile):
            f = load(hunk.path)
            if f.text is None:
                raise ToolError(f"Cannot delete {f.rel}: no such file")
            f.text = None
            summary.append(f"D {f.rel}")
        else:
            f = load(hunk.path)
            if f.text is None:
                raise ToolError(f"Cannot update {f.rel}: no such file")
            try:
                new_text = apply_chunks(f.text, f.rel, hunk.chunks)
            except PatchError as e:
                raise ToolError(str(e)) from None
            if hunk.move_path:
                dest = load(hunk.move_path)
                if dest.rel == f.rel:
                    f.text = new_text
                    summary.append(f"M {f.rel}")
                    continue
                if dest.text is not None:
                    raise ToolError(f"Cannot move {f.rel} to {dest.rel}: the destination exists")
                dest.text, dest.bom = new_text, f.bom
                f.text = None
                summary.append(f"R {f.rel} -> {dest.rel}")
            else:
                f.text = new_text
                summary.append(f"M {f.rel}")
    for f in files.values():
        f.final = None if f.text is None else join_bom(f.text, f.bom).encode("utf-8")
    return files, summary


def _commit(tools: FileTools, files: list[_File]) -> None:
    created_dirs: list[Path] = []
    done: list[_File] = []
    try:
        for f in files:
            if f.final is not None and f.original is None:
                created_dirs += tools.confined.make_parents(f.path)
        for f in files:
            if f.final is not None:
                atomic_write(f.path, f.final)
            else:
                os.unlink(f.path)
            done.append(f)
    except BaseException as failure:   # roll back on anything, then re-raise interrupts unchanged
        problems = []
        for f in reversed(done):
            try:
                if f.original is None:
                    f.path.unlink(missing_ok=True)
                else:
                    atomic_write(f.path, f.original)
            except OSError as e:
                problems.append(f"{f.rel} ({e})")
        for folder in reversed(created_dirs):
            try:
                folder.rmdir()
            except OSError:
                pass
        if not isinstance(failure, Exception):
            raise
        if problems:
            raise ToolError(f"apply_patch failed ({failure}) and could not restore: {', '.join(problems)}; "
                            "inspect these files before retrying") from failure
        raise ToolError(f"apply_patch failed and every file was restored: {failure}") from failure


def make_spec(tools: FileTools) -> ToolSpec:
    def handler(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        try:
            hunks = parse_patch(args["patch"])
        except PatchError as e:
            raise ToolError(str(e)) from None
        rels = []
        for raw in _paths(hunks):
            rels.append(tools.confined.resolve(raw)[1])
        if len(set(rels)) > MAX_FILES:
            raise ToolError(f"a patch may touch at most {MAX_FILES} files")
        tools.check_fences(ctx, rels)
        with tools.state.locked(rels):
            files, summary = _stage(tools, ctx, hunks)
            changed = [f for f in files.values() if f.final != f.original]
            for f in changed:
                tools.state.snapshot(ctx.run_id, f.rel, f.original)
            _commit(tools, [f for f in changed if f.final is not None] + [f for f in changed if f.final is None])
            for f in changed:
                if f.final is None:
                    tools.state.forget_read(ctx.run_id, f.rel)
                else:
                    tools.state.record_read(ctx.run_id, f.rel, sha256(f.final))
        diffs = []
        for f in changed:
            old = "" if f.original is None else f.original.decode("utf-8")
            new = "" if f.final is None else f.final.decode("utf-8")
            diffs.append({"path": f.rel, **unified_diff(f.rel, split_bom(old)[0], split_bom(new)[0],
                                                       created=f.original is None, deleted=f.final is None)})
        result: dict[str, Any] = {
            "added": [f.rel for f in changed if f.original is None],
            "modified": [f.rel for f in changed if f.original is not None and f.final is not None],
            "deleted": [f.rel for f in changed if f.final is None],
            "files": diffs,
            "output": "Success. Updated the following files:\n" + "\n".join(summary),
        }
        diagnostics = {}
        for f in changed:
            if f.final is not None:
                d = tools.diagnose(ctx, f.rel)
                if d is not None:
                    diagnostics[f.rel] = d
        if diagnostics:
            result["diagnostics"] = diagnostics
        return result

    return ToolSpec(
        name="fs.apply_patch", group="fs", tier="T1",
        description=(
            "Apply a patch to one or more workspace files, all or nothing. Format:\n"
            "*** Begin Patch\n"
            "*** Add File: path/new.py\n+line of the new file\n"
            "*** Delete File: path/old.py\n"
            "*** Update File: path/file.py\n*** Move to: path/renamed.py   (optional)\n"
            "@@ def some_function():   (optional line that locates the chunk)\n"
            " context line\n-removed line\n+added line\n"
            "*** End of File   (optional: the chunk is at the end of the file)\n"
            "*** End Patch\n"
            "Give about 3 lines of context around each change; context may differ in whitespace."),
        input_schema={"type": "object", "additionalProperties": False, "required": ["patch"],
                      "properties": {"patch": {"type": "string", "minLength": 1, "maxLength": 2_000_000}}},
        handler=handler,
        hints=Hints(read_only=False, destructive=True, idempotent=False, open_world=False),
        resources=lambda args: _resources(tools, args),
    )
