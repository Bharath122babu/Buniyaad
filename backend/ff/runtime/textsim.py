"""Text similarity for routing level L1 and goal-drift checks: a small TF-IDF index, no model tokens.

Words are lower-cased runs of letters and digits (Devanagari included), lightly stemmed, with English and Hinglish
stop words removed. `TfIdf` fits on a list of documents and scores a query by cosine similarity against each.
An embedding function (texts -> vectors) can replace the TF-IDF vectors when the model endpoint offers one.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from typing import Callable, Sequence

WORD = re.compile(r"[a-z0-9\u0900-\u097f]+")
STOP = frozenset("""a an the and or but if then than to of in on at by for with from into onto about as is are was were
be been being it its this that these those there here i me my we our you your he she they them his her their what which
who whom whose when where why how do does did done can could should would will shall may might must not no yes please
so up out over under again just also very all any each some more most other such only own same too s t ka ki ke hai
ho kar karo kya mein main se ko ne bhi aur ya par""".split())


def stem(word: str) -> str:
    for suffix in ("ing", "ies", "es", "ed", "ly", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[:-len(suffix)] + ("y" if suffix == "ies" else "")
    return word


def words(text: str) -> list[str]:
    return [stem(w) for w in WORD.findall(text.lower()) if w not in STOP and len(w) > 1]


def overlap(goal: str, step: str) -> float:
    """The share of the step's content words that also occur in the goal (0 when the step has none)."""
    s = set(words(step))
    if not s:
        return 0.0
    return len(s & set(words(goal))) / len(s)


Embed = Callable[[list[str]], list[list[float]]]


def _cos(a: dict[str, float] | Sequence[float], b: dict[str, float] | Sequence[float]) -> float:
    if isinstance(a, dict) and isinstance(b, dict):
        dot = sum(v * b.get(k, 0.0) for k, v in a.items())
        na, nb = math.sqrt(sum(v * v for v in a.values())), math.sqrt(sum(v * v for v in b.values()))
    else:
        va, vb = list(a), list(b)  # type: ignore[arg-type]
        dot = sum(x * y for x, y in zip(va, vb))
        na, nb = math.sqrt(sum(x * x for x in va)), math.sqrt(sum(y * y for y in vb))
    return dot / (na * nb) if na and nb else 0.0


class TfIdf:
    """How well a query matches each document: embeddings' cosine when `embed` is given, else TF-IDF coverage."""

    def __init__(self, docs: list[str], *, embed: Embed | None = None):
        self.docs = docs
        self.embed = embed
        self._vectors: list[list[float]] | None = None
        if embed is not None:
            try:
                self._vectors = embed(docs)
            except Exception:   # noqa: BLE001 - an embedding endpoint that fails falls back to TF-IDF
                self.embed, self._vectors = None, None
        tokenised = [Counter(words(d)) for d in docs]
        df: Counter[str] = Counter()
        for c in tokenised:
            df.update(c.keys())
        n = max(1, len(docs))
        self.idf = {w: math.log((1 + n) / (1 + k)) + 1.0 for w, k in df.items()}
        self.tfidf = [self._weigh(c) for c in tokenised]

    @property
    def kind(self) -> str:
        return "embeddings" if self._vectors is not None else "tfidf"

    def _weigh(self, counts: Counter[str]) -> dict[str, float]:
        return {w: (1 + math.log(k)) * self.idf.get(w, 0.0) for w, k in counts.items() if w in self.idf}

    def scores(self, query: str) -> list[float]:
        if self._vectors is not None and self.embed is not None:
            try:
                q = self.embed([query])[0]
                return [_cos(q, v) for v in self._vectors]
            except Exception:   # noqa: BLE001
                pass
        return self.coverage(query)

    def coverage(self, query: str) -> list[float]:
        """For each document, the IDF-weighted share of the query's words it contains (0-1). Short requests against
        keyword-rich documents: a document is not penalised for being long, and a word no document has (an unknown
        word) counts against every document alike."""
        q = set(words(query))
        if not q:
            return [0.0 for _ in self.docs]
        unseen = math.log(1 + max(1, len(self.docs))) + 1.0
        total = sum(self.idf.get(w, unseen) for w in q)
        return [sum(self.idf[w] for w in q if w in d) / total for d in self.tfidf]
