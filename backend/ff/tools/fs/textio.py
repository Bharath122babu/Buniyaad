"""Byte-level helpers shared by the file tools: BOM and line endings, binary sniffing, atomic writes, diffs."""
from __future__ import annotations

import difflib
import os
import tempfile
from pathlib import Path

from ..spec import ToolError

BOM = "\ufeff"
MAX_TEXT_BYTES = 10_000_000      # edit and apply_patch load the whole file; refuse anything larger
DIFF_LIMIT = 12_000              # characters of unified diff returned per file

_BINARY_SUFFIXES = {
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp", ".pdf", ".zip", ".gz", ".tgz", ".bz2", ".xz",
    ".7z", ".rar", ".jar", ".war", ".class", ".exe", ".dll", ".so", ".dylib", ".o", ".a", ".lib", ".pyc",
    ".wasm", ".bin", ".dat", ".sqlite", ".db", ".mp3", ".mp4", ".mov", ".avi", ".wav", ".flac", ".ogg",
    ".woff", ".woff2", ".ttf", ".otf", ".eot", ".psd", ".docx", ".xlsx", ".pptx", ".odt",
}


def split_bom(text: str) -> tuple[str, bool]:
    return (text[1:], True) if text.startswith(BOM) else (text, False)


def join_bom(text: str, bom: bool) -> str:
    return BOM + text if bom and not text.startswith(BOM) else text


def detect_ending(text: str) -> str:
    """OpenCode's rule: a file that contains any CRLF is a CRLF file."""
    return "\r\n" if "\r\n" in text else "\n"


def to_ending(text: str, ending: str) -> str:
    text = text.replace("\r\n", "\n")
    return text if ending == "\n" else text.replace("\n", "\r\n")


def looks_binary(path: Path, sample: bytes) -> bool:
    if path.suffix.lower() in _BINARY_SUFFIXES:
        return True
    if b"\x00" in sample:
        return True
    if not sample:
        return False
    try:
        sample.decode("utf-8")
        return False
    except UnicodeDecodeError as e:
        # A multi-byte character cut by the sample boundary is still text.
        if e.start >= len(sample) - 4:
            return False
    control = sum(1 for b in sample if b < 9 or 13 < b < 32)
    return control / len(sample) > 0.3


def read_text(path: Path, rel: str) -> tuple[bytes, str]:
    """The file's bytes and its strict UTF-8 text (BOM kept), for tools that rewrite the file."""
    size = path.stat().st_size
    if size > MAX_TEXT_BYTES:
        raise ToolError(f"{rel} is {size // 1_000_000} MB; files over {MAX_TEXT_BYTES // 1_000_000} MB are not edited")
    data = path.read_bytes()
    if looks_binary(path, data[:8192]):
        raise ToolError(f"{rel} is a binary file; it cannot be edited as text")
    try:
        return data, data.decode("utf-8")
    except UnicodeDecodeError:
        raise ToolError(f"{rel} is not UTF-8 text; it cannot be edited safely") from None


def atomic_write(path: Path, data: bytes) -> None:
    """Write through a temporary file in the same folder, fsync, then rename over the target.

    An existing file keeps its permission bits; a reader never sees a half-written file."""
    mode = path.stat().st_mode & 0o777 if path.exists() else None
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".ff-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None:
            os.chmod(temp, mode)
        else:
            umask = os.umask(0)
            os.umask(umask)
            os.chmod(temp, 0o666 & ~umask)
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except FileNotFoundError:
            pass
        raise


def unified_diff(rel: str, old: str, new: str, *, created: bool = False, deleted: bool = False,
                 limit: int = DIFF_LIMIT) -> dict:
    """A unified diff of the LF-normalised texts with change counts; the text is capped at ``limit``."""
    a = old.replace("\r\n", "\n").splitlines(keepends=True)
    b = new.replace("\r\n", "\n").splitlines(keepends=True)
    lines = list(difflib.unified_diff(a, b, fromfile="/dev/null" if created else f"a/{rel}",
                                      tofile="/dev/null" if deleted else f"b/{rel}"))
    additions = sum(1 for x in lines if x.startswith("+") and not x.startswith("+++"))
    deletions = sum(1 for x in lines if x.startswith("-") and not x.startswith("---"))
    text = "".join(x if x.endswith("\n") else x + "\n\\ No newline at end of file\n" for x in lines)
    return {"diff": text[:limit], "diff_truncated": len(text) > limit, "additions": additions,
            "deletions": deletions}
