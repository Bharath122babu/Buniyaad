"""Shared facts and schemes (design v3, B10). Public data only; never founder data.

Facts and schemes are loaded from JSON files, so the team can edit them
without code changes. Their version strings join the input hash of the
nodes that use them, so editing the data rebuilds exactly those nodes.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from .logic import evaluate, variables

DATA_DIR = Path(__file__).parent / "data"


@dataclass
class FactStore:
    version: str
    facts: list[dict[str, Any]]
    uses: dict[str, int] = field(default_factory=dict)   # fact id -> times reused by builds

    def for_scope(self, district: str | None, category: str | None, today: date | None = None) -> list[dict[str, Any]]:
        today = today or date.today()
        out = []
        for f in self.facts:
            if f.get("district") != district or f.get("category") != category:
                continue
            if f.get("expires_at") and date.fromisoformat(f["expires_at"]) < today:
                continue
            out.append(f)
        for f in out:
            self.uses[f["id"]] = self.uses.get(f["id"], 0) + 1
        return out


@dataclass
class SchemeBook:
    version: str
    schemes: list[dict[str, Any]]

    def validate(self) -> None:
        allowed = {"loan_need", "startup_gap_rupees", "category", "mode", "area_type"}
        for s in self.schemes:
            evaluate(s["rule"], {})  # raises on unknown operators
            unknown = variables(s["rule"]) - allowed
            if unknown:
                raise ValueError(f"scheme {s['id']} uses unknown variables {unknown}")


def _load(name: str, env: str) -> dict[str, Any]:
    path = Path(os.environ.get(env, DATA_DIR / name))
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def load_facts() -> FactStore:
    data = _load("demo_facts.json", "FF_FACTS_FILE")
    return FactStore(version=data["version"], facts=data["facts"])


def load_schemes() -> SchemeBook:
    data = _load("schemes.json", "FF_SCHEMES_FILE")
    book = SchemeBook(version=data["version"], schemes=data["schemes"])
    book.validate()
    return book
