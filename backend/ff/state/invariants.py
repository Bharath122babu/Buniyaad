"""Checks every proposed state must pass before it can be approved (design v3, B3).

`check` returns issues instead of raising, so the API can show all of
them at once and the Interviewer can turn each into a question. Errors
block approval; warnings need her explicit confirmation.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import ValidationError

from . import pointer
from .schema import BusinessState

Severity = Literal["error", "warning"]


@dataclass(frozen=True)
class Issue:
    path: str
    code: str
    severity: Severity
    message: str

    def as_dict(self) -> dict[str, str]:
        return {"path": self.path, "code": self.code, "severity": self.severity, "message": self.message}


# Identity and bank numbers must never be stored (design v3, B15).
_PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("aadhaar", re.compile(r"(?<!\d)\d{4}[ -]?\d{4}[ -]?\d{4}(?!\d)")),
    ("pan", re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")),
    ("ifsc", re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b")),
    ("bank_account", re.compile(r"(?<!\d)\d{11,18}(?!\d)")),
)


def find_pii(text: str) -> list[str]:
    return [name for name, rx in _PII_PATTERNS if rx.search(text)]


def _pydantic_issues(err: ValidationError) -> list[Issue]:
    issues = []
    for e in err.errors():
        path = pointer.join([str(p) for p in e["loc"]])
        issues.append(Issue(path, "schema." + e["type"], "error", e["msg"]))
    return issues


def check(doc: dict[str, Any]) -> list[Issue]:
    try:
        BusinessState.model_validate(doc)
    except ValidationError as err:
        return _pydantic_issues(err)

    issues: list[Issue] = []
    issues += _check_pii(doc)
    issues += _check_products(doc)
    issues += _check_plan(doc)
    issues += _check_capacity(doc)
    issues += _check_assumptions(doc)
    return issues


def errors(issues: list[Issue]) -> list[Issue]:
    return [i for i in issues if i.severity == "error"]


def warnings(issues: list[Issue]) -> list[Issue]:
    return [i for i in issues if i.severity == "warning"]


# System-generated identifiers are not free text and are skipped by the PII scan.
_ID_KEYS = frozenset({"id", "business_id", "ref", "path", "product_id", "schema_version", "at"})


def _check_pii(doc: dict[str, Any]) -> list[Issue]:
    issues = []
    for path, value in pointer.leaves(doc):
        tokens = pointer.parse(path)
        if tokens and tokens[-1] in _ID_KEYS:
            continue
        if isinstance(value, str):
            for kind in find_pii(value):
                issues.append(Issue(path, f"privacy.{kind}", "error", f"Looks like a {kind} number; these are never stored."))
    return issues


def _check_products(doc: dict[str, Any]) -> list[Issue]:
    issues = []
    seen: set[str] = set()
    for i, product in enumerate(doc.get("products", [])):
        base = f"/products/{i}"
        if product["id"] in seen:
            issues.append(Issue(base + "/id", "product.duplicate_id", "error", "Two products share an id."))
        seen.add(product["id"])
        if not product.get("inputs"):
            continue
        unit_cost = sum(c["amount"]["value"] for c in product["inputs"] if c["per"] == "unit")
        price = product.get("price", {}).get("value")
        if price is not None and price <= unit_cost:
            issues.append(Issue(base + "/price", "product.price_not_above_cost", "warning",
                                "The price does not cover the cost of making one unit."))
        if any(c["per"] != "unit" for c in product["inputs"]):
            issues.append(Issue(base + "/inputs", "product.input_not_per_unit", "error",
                                "Product inputs are per-unit costs; monthly or one-time costs belong in the plan."))
    return issues


def _check_plan(doc: dict[str, Any]) -> list[Issue]:
    issues = []
    product_ids = {p["id"] for p in doc.get("products", [])}
    plan = doc.get("plan", {})
    for pid in plan.get("daily_units", {}):
        if pid not in product_ids:
            issues.append(Issue(f"/plan/daily_units/{pointer.escape(pid)}", "plan.unknown_product", "error",
                                "Planned units refer to a product that does not exist."))
    for i, line in enumerate(plan.get("fixed_costs", [])):
        if line["per"] != "month":
            issues.append(Issue(f"/plan/fixed_costs/{i}/per", "plan.fixed_not_monthly", "error",
                                "Fixed costs are monthly."))
    for i, line in enumerate(plan.get("one_time_costs", [])):
        if line["per"] != "once":
            issues.append(Issue(f"/plan/one_time_costs/{i}/per", "plan.one_time_not_once", "error",
                                "One-time costs are paid once."))
    return issues


def _check_capacity(doc: dict[str, Any]) -> list[Issue]:
    hours = doc.get("founder", {}).get("hours_per_day", {}).get("value")
    if hours is None:
        return []
    prep = {p["id"]: p.get("prep_minutes", {}).get("value") for p in doc.get("products", [])}
    needed = 0
    for pid, units in doc.get("plan", {}).get("daily_units", {}).items():
        minutes = prep.get(pid)
        if minutes is None:
            return []
        needed += units["value"] * minutes
    if needed > round(hours * 60):
        return [Issue("/plan/daily_units", "plan.over_capacity", "warning",
                      "The planned units take more time than the hours she has each day.")]
    return []


def _check_assumptions(doc: dict[str, Any]) -> list[Issue]:
    issues = []
    for i, a in enumerate(doc.get("assumptions", [])):
        target = a["path"]
        if pointer.is_prefix("/derived", target) or not pointer.exists(doc, target):
            issues.append(Issue(f"/assumptions/{i}/path", "assumption.bad_path", "error",
                                "An assumption must point at a field in her plan."))
    return issues
