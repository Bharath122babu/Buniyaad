"""Parse and apply the apply_patch format (pure functions; no file system).

Ported to Python from Codex ``codex-rs/apply-patch`` (``src/parser.rs``, ``src/streaming_parser.rs``,
``src/file_update.rs``; https://github.com/openai/codex), Copyright 2025 OpenAI, Apache License 2.0
(see LICENSES/CODEX-LICENSE.txt and CODEX-NOTICE.txt). Grammar::

    *** Begin Patch
    *** Add File: <path>          followed by "+" lines (the new file's content)
    *** Delete File: <path>
    *** Update File: <path>
    *** Move to: <path>           optional, right after Update File
    @@ <context line>             optional; narrows where the next chunk applies ("@@" alone: no context)
     <context>  -<removed>  +<added>
    *** End of File               optional; the chunk applies at the end of the file
    *** End Patch

As in Codex, parsing is lenient about whitespace around the markers and about a heredoc wrapper
(``<<'EOF'`` ... ``EOF``) left around the patch, and strict about anything else: every other line is
an error that names its line number. Matching uses :func:`seek.seek_sequence`; context lines keep the
file's original text and line terminators. One deliberate change: a chunk with only "+" lines and an
``@@`` context inserts right after that context line (Codex appends it to the end of the file).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from itertools import pairwise

from .seek import seek_sequence

BEGIN_PATCH = "*** Begin Patch"
END_PATCH = "*** End Patch"
ADD_FILE = "*** Add File: "
DELETE_FILE = "*** Delete File: "
UPDATE_FILE = "*** Update File: "
MOVE_TO = "*** Move to: "
EOF_MARKER = "*** End of File"
CONTEXT = "@@ "
EMPTY_CONTEXT = "@@"
_HEADERS = "Valid hunk headers: '*** Add File: {path}', '*** Delete File: {path}', '*** Update File: {path}'"
_UNEXPECTED = ("Unexpected line found in update hunk: '{line}'. Every line should start with ' ' (context line), "
               "'+' (added line), or '-' (removed line)")


class PatchError(ValueError):
    pass


def _hunk_error(message: str, line_number: int) -> PatchError:
    return PatchError(f"invalid hunk at line {line_number}, {message}")


@dataclass
class Chunk:
    change_context: str | None = None
    old_lines: list[str] = field(default_factory=list)
    new_lines: list[str] = field(default_factory=list)
    #: (index in old_lines, index in new_lines) of lines parsed as context
    context_line_indices: list[tuple[int, int]] = field(default_factory=list)
    is_end_of_file: bool = False

    def push_context(self, line: str) -> None:
        self.context_line_indices.append((len(self.old_lines), len(self.new_lines)))
        self.old_lines.append(line)
        self.new_lines.append(line)

    @property
    def empty(self) -> bool:
        return not self.old_lines and not self.new_lines


@dataclass
class AddFile:
    path: str
    contents: str = ""


@dataclass
class DeleteFile:
    path: str


@dataclass
class UpdateFile:
    path: str
    move_path: str | None = None
    chunks: list[Chunk] = field(default_factory=list)


Hunk = AddFile | DeleteFile | UpdateFile


def _boundaries(lines: list[str]) -> list[str]:
    def strict(ls: list[str]) -> str | None:
        first = ls[0].strip() if ls else None
        last = ls[-1].strip() if ls else None
        if first == BEGIN_PATCH and last == END_PATCH:
            return None
        if first != BEGIN_PATCH:
            return "The first line of the patch must be '*** Begin Patch'"
        return "The last line of the patch must be '*** End Patch'"

    error = strict(lines)
    if error is None:
        return lines
    if len(lines) >= 4 and lines[0] in ("<<EOF", "<<'EOF'", '<<"EOF"') and lines[-1].endswith("EOF"):
        inner = lines[1:-1]
        if strict(inner) is None:
            return inner
    raise PatchError(f"invalid patch: {error}")


class _Parser:
    """Codex's streaming parser state machine, fed one line at a time."""

    def __init__(self) -> None:
        self.mode = "not_started"
        self.hunks: list[Hunk] = []
        self.line_number = 0
        self.update_line_number = 0

    def _ensure_update_not_empty(self, line: str) -> None:
        last = self.hunks[-1] if self.hunks else None
        if isinstance(last, UpdateFile):
            if not last.chunks and self.mode == "update":
                raise _hunk_error(f"Update file hunk for path '{last.path}' is empty", self.update_line_number)
            if last.chunks and last.chunks[-1].empty:
                if line == END_PATCH:
                    raise _hunk_error("Update hunk does not contain any lines", self.line_number)
                raise _hunk_error(_UNEXPECTED.format(line=line), self.line_number)

    def _headers(self, trimmed: str) -> bool:
        if trimmed == END_PATCH:
            self._ensure_update_not_empty(trimmed)
            self.mode = "ended"
            return True
        for marker, make, mode in ((ADD_FILE, AddFile, "add"), (DELETE_FILE, DeleteFile, "delete"),
                                   (UPDATE_FILE, UpdateFile, "update")):
            if trimmed.startswith(marker):
                self._ensure_update_not_empty(trimmed)
                path = trimmed[len(marker):]
                if not path.strip():
                    raise _hunk_error(f"'{trimmed}' names no path", self.line_number)
                self.hunks.append(make(path))
                self.mode = mode
                if mode == "update":
                    self.update_line_number = self.line_number
                return True
        return False

    def feed(self, line: str) -> None:
        self.line_number += 1
        trimmed = line.strip()
        mode = self.mode
        if mode == "not_started":
            if trimmed == BEGIN_PATCH:
                self.mode = "started"
                return
            raise PatchError("invalid patch: The first line of the patch must be '*** Begin Patch'")
        if mode in ("started", "delete"):
            if self._headers(trimmed):
                return
            raise _hunk_error(f"'{trimmed}' is not a valid hunk header. {_HEADERS}", self.line_number)
        if mode == "add":
            if self._headers(trimmed):
                return
            if line.startswith("+"):
                hunk = self.hunks[-1]
                assert isinstance(hunk, AddFile)
                hunk.contents += line[1:] + "\n"
                return
            raise _hunk_error(f"'{trimmed}' is not a valid hunk header. {_HEADERS}", self.line_number)
        if mode == "update":
            self._update_line(line)
            return
        if trimmed:   # ended
            raise PatchError("invalid patch: The last line of the patch must be '*** End Patch'")

    def _update_line(self, line: str) -> None:
        update_line = line.rstrip()
        if self._headers(update_line):
            return
        hunk = self.hunks[-1]
        assert isinstance(hunk, UpdateFile)
        chunks = hunk.chunks
        last = chunks[-1] if chunks else None
        if last is not None and last.is_end_of_file:
            if not update_line:
                return
            if update_line != EMPTY_CONTEXT and not update_line.startswith(CONTEXT):
                raise _hunk_error(f"Expected update hunk to start with a @@ context marker, got: '{line}'",
                                  self.line_number)
        if not chunks and hunk.move_path is None and update_line.startswith(MOVE_TO):
            hunk.move_path = update_line[len(MOVE_TO):]
            return
        is_context_marker = update_line == EMPTY_CONTEXT or update_line.startswith(CONTEXT)
        if is_context_marker and last is not None and last.empty:
            raise _hunk_error(_UNEXPECTED.format(line=line), self.line_number)
        if update_line == EMPTY_CONTEXT:
            chunks.append(Chunk())
            return
        if update_line.startswith(CONTEXT):
            chunks.append(Chunk(change_context=update_line[len(CONTEXT):]))
            return
        if update_line == EOF_MARKER:
            if last is not None and last.empty:
                raise _hunk_error("Update hunk does not contain any lines", self.line_number)
            if last is not None:
                last.is_end_of_file = True
            return
        if line == "" or line[0] in " +-":
            if not chunks:
                chunks.append(Chunk())
            chunk = chunks[-1]
            if line == "":
                chunk.push_context("")
            elif line[0] == " ":
                chunk.push_context(line[1:])
            elif line[0] == "+":
                chunk.new_lines.append(line[1:])
            else:
                chunk.old_lines.append(line[1:])
            return
        if last is not None and not last.empty:
            raise _hunk_error(f"Expected update hunk to start with a @@ context marker, got: '{line}'",
                              self.line_number)
        raise _hunk_error(_UNEXPECTED.format(line=line), self.line_number)


def parse_patch(text: str) -> list[Hunk]:
    lines = [ln.removesuffix("\r") for ln in text.strip().split("\n")]
    parser = _Parser()
    for line in _boundaries(lines):
        parser.feed(line)
    if parser.mode != "ended":
        raise PatchError("invalid patch: The last line of the patch must be '*** End Patch'")
    if not parser.hunks:
        raise PatchError("invalid patch: the patch contains no file operations")
    return parser.hunks


# -- applying an update to text ----------------------------------------------------------------------

@dataclass
class _Line:
    text: str
    end: str      # "\n", "\r\n" or "" (last line without a terminator)


def _split_lines(text: str) -> list[_Line]:
    """Split on \\n only (str.splitlines would also split on \\r, \\x0b, \\x1c..., which are line content)."""
    out: list[_Line] = []
    parts = text.split("\n")
    for i, part in enumerate(parts):
        last = i == len(parts) - 1
        if last:
            if part:
                out.append(_Line(part, ""))
        elif part.endswith("\r"):
            out.append(_Line(part[:-1], "\r\n"))
        else:
            out.append(_Line(part, "\n"))
    return out


Replacement = tuple[int, int, list[str]]


def compute_replacements(original: list[str], path: str, chunks: list[Chunk]) -> list[Replacement]:
    replacements: list[Replacement] = []
    line_index = 0
    for chunk in chunks:
        if chunk.change_context is not None:
            found = seek_sequence(original, [chunk.change_context], line_index, False)
            if found is None:
                raise PatchError(f"Failed to find context '{chunk.change_context}' in {path}")
            line_index = found + 1
        if not chunk.old_lines:
            at = line_index if chunk.change_context is not None else len(original)
            replacements.append((at, 0, list(chunk.new_lines)))
            continue
        pattern, new_slice = chunk.old_lines, chunk.new_lines
        found = seek_sequence(original, pattern, line_index, chunk.is_end_of_file)
        if found is None and pattern and pattern[-1] == "":
            pattern = pattern[:-1]
            if new_slice and new_slice[-1] == "":
                new_slice = new_slice[:-1]
            found = seek_sequence(original, pattern, line_index, chunk.is_end_of_file)
        if found is None:
            raise PatchError(f"Failed to find expected lines in {path}:\n" + "\n".join(chunk.old_lines))
        old_start = new_start = 0
        for old_ctx, new_ctx in chunk.context_line_indices:
            if old_ctx >= len(pattern) or new_ctx >= len(new_slice):
                break
            if old_start != old_ctx or new_start != new_ctx:
                replacements.append((found + old_start, old_ctx - old_start, list(new_slice[new_start:new_ctx])))
            old_start, new_start = old_ctx + 1, new_ctx + 1
        if old_start != len(pattern) or new_start != len(new_slice):
            replacements.append((found + old_start, len(pattern) - old_start, list(new_slice[new_start:])))
        line_index = found + len(pattern)
    replacements.sort(key=lambda r: r[0])
    for (a, a_len, _), (b, _, _) in pairwise(replacements):
        if a + a_len > b:
            raise PatchError(f"Chunks overlap in {path}; give each chunk distinct lines, in file order")
    return replacements


def apply_chunks(text: str, path: str, chunks: list[Chunk]) -> str:
    """The new text of a file after an Update hunk's chunks; context lines keep their original bytes."""
    lines = _split_lines(text)
    ending = "\r\n" if sum(ln.end == "\r\n" for ln in lines) > sum(ln.end == "\n" for ln in lines) else "\n"
    replacements = compute_replacements([ln.text for ln in lines], path, chunks)
    for start, length, new in reversed(replacements):
        lines[start:start + length] = [_Line(t, ending) for t in new]
    for ln in lines[:-1]:
        if ln.end == "":
            ln.end = ending
    return "".join(ln.text + ln.end for ln in lines)
