"""Find a run of lines in a file with decreasing strictness.

Ported to Python from Codex ``codex-rs/apply-patch/src/seek_sequence.rs`` (https://github.com/openai/codex),
Copyright 2025 OpenAI, Apache License 2.0 (see LICENSES/CODEX-LICENSE.txt and CODEX-NOTICE.txt).
Passes: exact, ignoring trailing whitespace, ignoring both ends' whitespace, then with typographic Unicode
punctuation and odd spaces normalised to ASCII. With ``eof`` the search starts at the end of the file so a
chunk meant for the file's tail lands there.
"""
from __future__ import annotations

from collections.abc import Callable

_PUNCTUATION = str.maketrans({
    **{c: "-" for c in "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"},
    **{c: "'" for c in "\u2018\u2019\u201a\u201b"},
    **{c: '"' for c in "\u201c\u201d\u201e\u201f"},
    **{c: " " for c in "\u00a0\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u202f\u205f\u3000"},
})


def normalise(text: str) -> str:
    return text.strip().translate(_PUNCTUATION)


_PASSES: tuple[Callable[[str], str], ...] = (lambda s: s, str.rstrip, str.strip, normalise)


def seek_sequence(lines: list[str], pattern: list[str], start: int, eof: bool) -> int | None:
    """Index of the first line of ``pattern`` in ``lines`` at or after ``start``, or None."""
    if not pattern:
        return start
    if len(pattern) > len(lines):
        return None
    search_start = max(len(lines) - len(pattern), start) if eof else start
    last = len(lines) - len(pattern)
    for key in _PASSES:
        wanted = [key(p) for p in pattern]
        for i in range(search_start, last + 1):
            if all(key(lines[i + k]) == wanted[k] for k in range(len(pattern))):
                return i
    return None
