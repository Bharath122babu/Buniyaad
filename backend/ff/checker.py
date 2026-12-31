"""Checker rules for assets (design v3, B8). Rules first; the LLM judge only for market claims.

`check_text` returns one result per rule. Any failed rule with severity
"repair" sends the asset back to the Builder with the rule's message;
"block" failures (privacy) are never shown.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Literal

from . import render
from .state.invariants import find_pii

Severity = Literal["repair", "block", "warn"]

BANNED = (
    "guarantee", "guaranteed", "assured income", "sure profit", "loan will be approved", "100%",
    "गारंटी", "पक्का मुनाफ़ा", "पक्का मुनाफा", "लोन मिल जाएगा", "pakka munafa",
)


@dataclass(frozen=True)
class CheckResult:
    rule: str
    severity: Severity
    passed: bool
    message: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _devanagari_share(text: str) -> float:
    letters = [c for c in render.strip_placeholders(text) if c.isalpha()]
    if not letters:
        return 1.0
    return sum("\u0900" <= c <= "\u097f" for c in letters) / len(letters)


def check_text(parts: list[str], allowed_placeholders: set[str], lang: str,
               required_sections: list[str] | None = None, section_count: int | None = None,
               judge_claims: list[dict[str, Any]] | None = None) -> list[CheckResult]:
    text = "\n".join(parts)
    results: list[CheckResult] = []

    unknown = sorted(set(render.used_placeholders(text)) - allowed_placeholders)
    results.append(CheckResult("consistency.placeholders_known", "repair", not unknown,
                               f"Unknown placeholders: {', '.join(unknown)}. Use only: {', '.join(sorted(allowed_placeholders))}."
                               if unknown else ""))
    digits = render.bare_digits(text)
    results.append(CheckResult("consistency.no_bare_numbers", "repair", not digits,
                               "Write no digits; use placeholders for every number." if digits else ""))
    if required_sections is not None:
        ok = section_count == len(required_sections)
        results.append(CheckResult("completeness.sections", "repair", ok,
                                   f"Write exactly these sections, in order: {', '.join(required_sections)}." if not ok else ""))
    if lang == "hi":
        share = _devanagari_share(text)
        results.append(CheckResult("language.script", "repair", share >= 0.6,
                                   "Write in Hindi, in Devanagari script." if share < 0.6 else ""))
    low = text.lower()
    banned = [b for b in BANNED if b in low]
    results.append(CheckResult("safety.no_promises", "repair", not banned,
                               f"Remove promises such as: {', '.join(banned)}." if banned else ""))
    pii = find_pii(render.strip_placeholders(text))
    results.append(CheckResult("privacy.no_identity_numbers", "block", not pii,
                               "The text contains what looks like an identity or bank number." if pii else ""))
    if judge_claims is not None:
        bad = [c["text"] for c in judge_claims if c["verdict"] == "unsupported"]
        results.append(CheckResult("provenance.claims_supported", "repair", not bad,
                                   "Remove or label as estimates these unsupported claims: " + "; ".join(bad) if bad else ""))
    return results


def failures(results: list[CheckResult]) -> list[CheckResult]:
    return [r for r in results if not r.passed]


def repair_messages(results: list[CheckResult]) -> list[str]:
    return [f"[{r.rule}] {r.message}" for r in results if not r.passed and r.severity == "repair"]


def status_of(results: list[CheckResult]) -> Literal["ready", "needs_review", "blocked"]:
    if any(not r.passed and r.severity == "block" for r in results):
        return "blocked"
    if any(not r.passed and r.severity == "repair" for r in results):
        return "needs_review"
    return "ready"
