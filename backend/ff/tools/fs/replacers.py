"""The edit replacer chain: find the span of a file that ``old_string`` means, tolerating model drift.

Ported to Python from OpenCode ``packages/opencode/src/tool/edit.ts`` (tag v1.19.0,
https://github.com/anomalyco/opencode), Copyright (c) 2025 opencode, MIT licence (see
LICENSES/OPENCODE-LICENSE.txt). OpenCode credits the approaches to Cline's diff-apply evals and Gemini
CLI's editCorrector. The order of the chain, the similarity thresholds, the uniqueness rule, the
disproportionate-match guard and the error messages are kept as in the original.

Each replacer yields candidate substrings of ``content``. :func:`replace` takes the first candidate that
occurs in the file exactly once (or every occurrence with ``replace_all``); a candidate that occurs more
than once is skipped in favour of the next replacer, so a fuzzy matcher never picks one of several
equally good spans.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Iterator

Replacer = Callable[[str, str], Iterator[str]]

SINGLE_CANDIDATE_SIMILARITY_THRESHOLD = 0.65
MULTIPLE_CANDIDATES_SIMILARITY_THRESHOLD = 0.65

NOT_FOUND = ("Could not find oldString in the file. It must match exactly, including whitespace, "
             "indentation, and line endings.")
MULTIPLE = "Found multiple matches for oldString. Provide more surrounding context to make the match unique."
DISPROPORTIONATE = ("Refusing replacement because the matched span is much larger than oldString. Re-read the "
                    "file and provide the full exact oldString for the intended replacement.")
IDENTICAL = "No changes to apply: oldString and newString are identical."
EMPTY_OLD = ("oldString cannot be empty when editing an existing file. Provide the exact text to replace, or "
             "use write for an intentional full-file replacement.")


class ReplaceError(ValueError):
    pass


def levenshtein(a: str, b: str) -> int:
    if a == "" or b == "":
        return max(len(a), len(b))
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            current[j] = min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb))
        previous = current
    return previous[-1]


def _span(lines: list[str], start: int, end: int) -> tuple[int, int]:
    """Character offsets of lines[start..end] (inclusive) in "\\n".join(lines)."""
    begin = sum(len(lines[k]) + 1 for k in range(start))
    finish = begin + sum(len(lines[k]) for k in range(start, end + 1)) + (end - start)
    return begin, finish


def simple_replacer(content: str, find: str) -> Iterator[str]:
    yield find


def line_trimmed_replacer(content: str, find: str) -> Iterator[str]:
    original = content.split("\n")
    search = find.split("\n")
    if search[-1] == "":
        search.pop()
    for i in range(len(original) - len(search) + 1):
        if all(original[i + j].strip() == search[j].strip() for j in range(len(search))):
            begin, end = _span(original, i, i + len(search) - 1)
            yield content[begin:end]


def _similarity(original: list[str], search: list[str], start: int, end: int, early_exit: bool) -> float:
    actual = end - start + 1
    lines_to_check = min(len(search) - 2, actual - 2)
    if lines_to_check <= 0:
        return 1.0
    similarity = 0.0
    j = 1
    while j < len(search) - 1 and j < actual - 1:
        a = original[start + j].strip()
        b = search[j].strip()
        longest = max(len(a), len(b))
        if longest:
            if early_exit:
                similarity += (1 - levenshtein(a, b) / longest) / lines_to_check
                if similarity >= SINGLE_CANDIDATE_SIMILARITY_THRESHOLD:
                    break
            else:
                similarity += 1 - levenshtein(a, b) / longest
        j += 1
    return similarity if early_exit else similarity / lines_to_check


def block_anchor_replacer(content: str, find: str) -> Iterator[str]:
    original = content.split("\n")
    search = find.split("\n")
    if len(search) < 3:
        return
    if search[-1] == "":
        search.pop()
    first, last = search[0].strip(), search[-1].strip()
    size = len(search)
    max_delta = max(1, size // 4)
    candidates: list[tuple[int, int]] = []
    for i in range(len(original)):
        if original[i].strip() != first:
            continue
        for j in range(i + 2, len(original)):
            if original[j].strip() == last:
                if abs((j - i + 1) - size) <= max_delta:
                    candidates.append((i, j))
                break   # only the first occurrence of the last line
    if not candidates:
        return
    if len(candidates) == 1:
        start, end = candidates[0]
        if _similarity(original, search, start, end, early_exit=True) >= SINGLE_CANDIDATE_SIMILARITY_THRESHOLD:
            begin, finish = _span(original, start, end)
            yield content[begin:finish]
        return
    best, best_score = None, -1.0
    for start, end in candidates:
        score = _similarity(original, search, start, end, early_exit=False)
        if score > best_score:
            best, best_score = (start, end), score
    if best is not None and best_score >= MULTIPLE_CANDIDATES_SIMILARITY_THRESHOLD:
        begin, finish = _span(original, *best)
        yield content[begin:finish]


def _normalize_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def whitespace_normalized_replacer(content: str, find: str) -> Iterator[str]:
    normalized_find = _normalize_whitespace(find)
    lines = content.split("\n")
    for line in lines:
        normalized_line = _normalize_whitespace(line)
        if normalized_line == normalized_find:
            yield line
        elif normalized_find and normalized_find in normalized_line:
            words = find.strip().split()
            if words:
                match = re.search(r"\s+".join(re.escape(w) for w in words), line)
                if match:
                    yield match.group(0)
    find_lines = find.split("\n")
    if len(find_lines) > 1:
        for i in range(len(lines) - len(find_lines) + 1):
            block = "\n".join(lines[i:i + len(find_lines)])
            if _normalize_whitespace(block) == normalized_find:
                yield block


def _remove_indentation(text: str) -> str:
    lines = text.split("\n")
    non_empty = [line for line in lines if line.strip()]
    if not non_empty:
        return text
    indent = min(len(line) - len(line.lstrip()) for line in non_empty)
    return "\n".join(line if not line.strip() else line[indent:] for line in lines)


def indentation_flexible_replacer(content: str, find: str) -> Iterator[str]:
    normalized_find = _remove_indentation(find)
    content_lines = content.split("\n")
    find_lines = find.split("\n")
    for i in range(len(content_lines) - len(find_lines) + 1):
        block = "\n".join(content_lines[i:i + len(find_lines)])
        if _remove_indentation(block) == normalized_find:
            yield block


_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "'": "'", '"': '"', "`": "`", "\\": "\\", "\n": "\n", "$": "$"}
_ESCAPE_RE = re.compile(r"\\(n|t|r|'|\"|`|\\|\n|\$)")


def _unescape(text: str) -> str:
    return _ESCAPE_RE.sub(lambda m: _ESCAPES[m.group(1)], text)


def escape_normalized_replacer(content: str, find: str) -> Iterator[str]:
    unescaped = _unescape(find)
    if unescaped in content:
        yield unescaped
    lines = content.split("\n")
    find_lines = unescaped.split("\n")
    for i in range(len(lines) - len(find_lines) + 1):
        block = "\n".join(lines[i:i + len(find_lines)])
        if _unescape(block) == unescaped:
            yield block


def multi_occurrence_replacer(content: str, find: str) -> Iterator[str]:
    start = 0
    while find:
        index = content.find(find, start)
        if index == -1:
            break
        yield find
        start = index + len(find)


def trimmed_boundary_replacer(content: str, find: str) -> Iterator[str]:
    trimmed = find.strip()
    if trimmed == find:
        return
    if trimmed in content:
        yield trimmed
    lines = content.split("\n")
    find_lines = find.split("\n")
    for i in range(len(lines) - len(find_lines) + 1):
        block = "\n".join(lines[i:i + len(find_lines)])
        if block.strip() == trimmed:
            yield block


def context_aware_replacer(content: str, find: str) -> Iterator[str]:
    find_lines = find.split("\n")
    if len(find_lines) < 3:
        return
    if find_lines[-1] == "":
        find_lines.pop()
    content_lines = content.split("\n")
    first, last = find_lines[0].strip(), find_lines[-1].strip()
    for i in range(len(content_lines)):
        if content_lines[i].strip() != first:
            continue
        for j in range(i + 2, len(content_lines)):
            if content_lines[j].strip() == last:
                block_lines = content_lines[i:j + 1]
                if len(block_lines) == len(find_lines):
                    matching = total = 0
                    for k in range(1, len(block_lines) - 1):
                        a, b = block_lines[k].strip(), find_lines[k].strip()
                        if a or b:
                            total += 1
                            matching += a == b
                    if total == 0 or matching / total >= 0.5:
                        yield "\n".join(block_lines)
                        break
                break


CHAIN: tuple[tuple[str, Replacer], ...] = (
    ("simple", simple_replacer),
    ("line_trimmed", line_trimmed_replacer),
    ("block_anchor", block_anchor_replacer),
    ("whitespace_normalized", whitespace_normalized_replacer),
    ("indentation_flexible", indentation_flexible_replacer),
    ("escape_normalized", escape_normalized_replacer),
    ("trimmed_boundary", trimmed_boundary_replacer),
    ("context_aware", context_aware_replacer),
    ("multi_occurrence", multi_occurrence_replacer),
)


def is_disproportionate_match(search: str, old: str) -> bool:
    old_lines = len(old.split("\n"))
    search_lines = len(search.split("\n"))
    if search_lines >= max(old_lines + 3, old_lines * 2):
        return True
    if old_lines == 1:
        return False
    return len(search.strip()) > max(len(old.strip()) + 500, len(old.strip()) * 4)


def replace(content: str, old: str, new: str, replace_all: bool = False) -> tuple[str, str, int]:
    """(new content, name of the replacer that matched, number of replacements), or ReplaceError."""
    if old == new:
        raise ReplaceError(IDENTICAL)
    if old == "":
        raise ReplaceError(EMPTY_OLD)
    not_found = True
    for name, replacer in CHAIN:
        for search in replacer(content, old):
            index = content.find(search)
            if index == -1 or search == "":
                continue
            not_found = False
            if is_disproportionate_match(search, old):
                raise ReplaceError(DISPROPORTIONATE)
            if replace_all:
                return content.replace(search, new), name, content.count(search)
            if index != content.rfind(search):
                continue
            return content[:index] + new + content[index + len(search):], name, 1
    raise ReplaceError(NOT_FOUND if not_found else MULTIPLE)
