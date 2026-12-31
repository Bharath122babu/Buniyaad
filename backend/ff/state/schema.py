"""Business state schema (design v3, section B3).

The state is built up during intake, so every section is optional while
she talks. `missing_required` says which fields still need an answer, in
the order the Interviewer should ask for them. Money is always integer
paise; floats never hold money.
"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from . import pointer

SCHEMA_VERSION = "3.0"

T = TypeVar("T")

Paise = Annotated[int, Field(ge=0, strict=True)]
Source = Literal["founder_said", "fact", "guess", "computed", "observed", "default"]
Lang = Literal["hi", "en"]

CATEGORY_CODES = (
    "FOOD_TIFFIN",
    "FOOD_SNACKS",
    "TAILORING",
    "BEAUTY",
    "RETAIL_KIRANA",
    "HANDICRAFT",
    "OTHER",
)
CategoryCode = Literal[
    "FOOD_TIFFIN", "FOOD_SNACKS", "TAILORING", "BEAUTY", "RETAIL_KIRANA", "HANDICRAFT", "OTHER"
]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Sourced(Strict, Generic[T]):
    value: T
    source: Source
    ref: str | None = None
    at: datetime | None = None


class Location(Strict):
    district: str = Field(min_length=1)
    state: str = Field(min_length=1)
    area_type: Literal["urban", "semi_urban", "rural"]


class Founder(Strict):
    alias: str | None = Field(default=None, min_length=1, max_length=60)
    language: Lang = "hi"
    mode: Literal["voice", "text"] = "voice"
    location: Location | None = None
    hours_per_day: Sourced[Annotated[float, Field(ge=0.5, le=16)]] | None = None
    skills: list[str] = Field(default_factory=list)


class Idea(Strict):
    category: CategoryCode
    description: str = Field(min_length=1, max_length=500)
    mode: Literal["home", "stall", "shop", "online"]


class Money(Strict):
    savings: Sourced[Paise] | None = None
    max_loss: Sourced[Paise] | None = None
    loan_need: Literal["none", "small", "scheme"] | None = None


class CostLine(Strict):
    item: str = Field(min_length=1, max_length=80)
    amount: Sourced[Paise]
    per: Literal["unit", "month", "once"]


class Product(Strict):
    id: str = Field(pattern=r"^[a-z0-9_]{1,32}$")
    name: dict[Lang, str]
    unit: str = Field(min_length=1, max_length=20)
    inputs: list[CostLine] = Field(default_factory=list)
    price: Sourced[Paise] | None = None
    prep_minutes: Sourced[Annotated[int, Field(ge=0, le=600)]] | None = None


class Segment(Strict):
    id: str = Field(pattern=r"^[a-z0-9_]{1,32}$")
    who: dict[Lang, str]
    where: str | None = None
    reach_per_day: Sourced[Annotated[int, Field(ge=0)]] | None = None


class Channel(Strict):
    kind: Literal["walk_in", "whatsapp", "ondc", "phone"]
    setup_cost: Sourced[Paise]


class Plan(Strict):
    daily_units: dict[str, Sourced[Annotated[int, Field(ge=0, le=10000)]]] = Field(default_factory=dict)
    open_days_per_month: Sourced[Annotated[int, Field(ge=1, le=31)]] | None = None
    fixed_costs: list[CostLine] = Field(default_factory=list)
    one_time_costs: list[CostLine] = Field(default_factory=list)


class Test(Strict):
    metric: Literal["avg_daily_units", "avg_price", "avg_daily_sales", "margin_pct"]
    product_id: str | None = None
    op: Literal[">=", "<="]
    tolerance_pct: float = Field(default=10, ge=0, le=100)
    window_days: int = Field(default=7, ge=1, le=60)
    min_days: int = Field(default=5, ge=1, le=60)


class Assumption(Strict):
    id: str = Field(pattern=r"^[a-z0-9_]{1,48}$")
    path: str
    label: dict[Lang, str]
    test: Test | None = None


class Decision(Strict):
    id: str
    question: str
    chosen: str
    at: datetime


class BusinessState(Strict):
    schema_version: Literal["3.0"] = SCHEMA_VERSION
    business_id: str
    version: int = Field(ge=0)
    founder: Founder = Field(default_factory=Founder)
    idea: Idea | None = None
    money: Money = Field(default_factory=Money)
    products: list[Product] = Field(default_factory=list)
    segments: list[Segment] = Field(default_factory=list)
    channels: list[Channel] = Field(default_factory=list)
    plan: Plan = Field(default_factory=Plan)
    assumptions: list[Assumption] = Field(default_factory=list)
    fact_refs: list[str] = Field(default_factory=list)
    decisions: list[Decision] = Field(default_factory=list)
    derived: dict[str, Any] = Field(default_factory=dict)


def empty_state(business_id: str, language: Lang = "hi") -> dict[str, Any]:
    """A fresh version-0 state as a plain JSON document."""
    state = BusinessState(business_id=business_id, version=0, founder=Founder(language=language))
    return dump(state)


def dump(state: BusinessState) -> dict[str, Any]:
    return state.model_dump(mode="json", exclude_none=True)


# Paths the Interviewer must fill before a first compile, highest priority first.
REQUIRED_PATHS: tuple[str, ...] = (
    "/founder/alias",
    "/idea",
    "/founder/location",
    "/money/savings",
    "/founder/hours_per_day",
    "/products/0",
    "/products/*/price",
    "/products/*/inputs/0",
    "/products/*/prep_minutes",
    "/plan/daily_units",
    "/plan/open_days_per_month",
    "/plan/one_time_costs/0",
    "/plan/fixed_costs/0",
    "/money/loan_need",
)


def missing_required(doc: dict[str, Any]) -> list[str]:
    """Required paths not yet present, in asking order.

    Wildcard paths expand per product, so a second product without a
    price shows up as its own missing path.
    """
    missing: list[str] = []
    for path in REQUIRED_PATHS:
        if pointer.WILDCARD in pointer.parse(path):
            for concrete in pointer.expand(doc, path):
                if not pointer.exists(doc, concrete):
                    missing.append(concrete)
            continue
        if not pointer.exists(doc, path):
            missing.append(path)
            continue
        value = pointer.get(doc, path)
        if value in ({}, []):
            missing.append(path)
    return missing
