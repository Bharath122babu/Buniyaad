"""Deterministic parsing of spoken amounts and counts in Hindi, Hinglish and English.

Used by the offline fake LLM so the demo works without a key, and by the
read-back of ledger entries. "pachchees hazaar", "25 हज़ार", "₹25,000" and
"25k" all parse to 25000.
"""
from __future__ import annotations

import re
import unicodedata

def _nfd(text: str) -> str:
    # Nukta letters (ज़) exist precomposed and decomposed; compare everything decomposed.
    return unicodedata.normalize("NFD", text)


_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")

_WORDS = {
    # Hinglish
    "ek": 1, "do": 2, "teen": 3, "char": 4, "chaar": 4, "paanch": 5, "panch": 5, "chhe": 6, "che": 6,
    "saat": 7, "aath": 8, "nau": 9, "das": 10, "gyarah": 11, "barah": 12, "pandrah": 15, "bees": 20,
    "pachchees": 25, "pachees": 25, "tees": 30, "paintees": 35, "chalis": 40, "chaalis": 40, "pachas": 50,
    "pachaas": 50, "saath": 60, "sattar": 70, "assi": 80, "nabbe": 90, "sau": 100, "dedh": 1.5, "dhai": 2.5,
    # Devanagari
    "एक": 1, "दो": 2, "तीन": 3, "चार": 4, "पाँच": 5, "पांच": 5, "छह": 6, "छः": 6, "सात": 7, "आठ": 8,
    "नौ": 9, "दस": 10, "ग्यारह": 11, "बारह": 12, "पंद्रह": 15, "अठारह": 18, "तेईस": 23, "बीस": 20, "पच्चीस": 25, "तीस": 30, "चालीस": 40, "पचास": 50, "साठ": 60,
    "सत्तर": 70, "अस्सी": 80, "नब्बे": 90, "सौ": 100, "डेढ़": 1.5, "ढाई": 2.5,
    # English
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "hundred": 100,
}

_MULTIPLIERS = {
    "hazaar": 1000, "hazar": 1000, "hajar": 1000, "हज़ार": 1000, "हजार": 1000, "thousand": 1000, "k": 1000,
    "lakh": 100000, "lac": 100000, "लाख": 100000,
}

# Words are runs of anything but spaces, digits and punctuation; \w would split Devanagari at vowel signs.
_WORDS = {_nfd(k): v for k, v in _WORDS.items()}
_MULTIPLIERS = {_nfd(k): v for k, v in _MULTIPLIERS.items()}

_TOKEN = re.compile(r"\d+(?:\.\d+)?|[^\s\d.,!?।()\-:;'\"]+")


def _tokens(text: str) -> list[str]:
    cleaned = _nfd(text).translate(_DEVANAGARI_DIGITS).replace(",", "").replace("₹", " ₹ ").lower()
    cleaned = re.sub(r"(\d)\s*k\b", r"\1 k", cleaned)
    return _TOKEN.findall(cleaned)


_CURRENCY = {_nfd(w) for w in ("₹", "रुपये", "रुपए", "रुपया", "रुपय", "रूपये", "rupees", "rupee", "rupaye", "rupay", "rs", "rs.")}
_ONE_WORDS = {_nfd(w) for w in ("एक", "ek", "one", "a")}


def _quantities(text: str) -> list[tuple[float, bool, str, str]]:
    """(value, written as a word, token before, token after) for every quantity, in order."""
    out: list[tuple[float, bool, str, str]] = []
    toks = _tokens(text)
    i = 0
    while i < len(toks):
        tok = toks[i]
        value: float | None = None
        if re.fullmatch(r"\d+(?:\.\d+)?", tok):
            value = float(tok)
        elif tok in _WORDS:
            value = float(_WORDS[tok])
        if value is None:
            i += 1
            continue
        j = i + 1
        while j < len(toks) and toks[j] in _MULTIPLIERS:
            value *= _MULTIPLIERS[toks[j]]
            j += 1
        out.append((value, tok in _WORDS, toks[i - 1] if i > 0 else "", toks[j] if j < len(toks) else ""))
        i = j
    return out


def numbers(text: str) -> list[float]:
    """Every quantity in the text, with multipliers applied, in order."""
    return [q[0] for q in _quantities(text)]


def _drop_articles(qs: list[tuple[float, bool, str, str]]) -> list[tuple[float, bool, str, str]]:
    """'एक थाली में 23 रुपये': the word 'one' before a noun is an article when another number follows."""
    if len(qs) < 2:
        return qs
    return [q for q in qs if not (q[1] and q[0] == 1 and _nfd(q[2]) not in _CURRENCY and q[3] not in _CURRENCY)] or qs


def first_number(text: str) -> float | None:
    found = _drop_articles(_quantities(text))
    return found[0][0] if found else None


def rupees_to_paise(text: str) -> int | None:
    """The amount in the text, in paise: the one marked as rupees if any, else the first."""
    qs = _quantities(text)
    marked = [q for q in qs if q[2] in _CURRENCY or q[3] in _CURRENCY]
    pick = marked[0] if marked else (_drop_articles(qs)[0] if qs else None)
    return None if pick is None else int(round(pick[0] * 100))


def has_any(text: str, words: tuple[str, ...]) -> bool:
    low = _nfd(text.lower())
    return any(_nfd(w) in low for w in words)


def slug(text: str, fallback: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:32]
    return s or fallback
