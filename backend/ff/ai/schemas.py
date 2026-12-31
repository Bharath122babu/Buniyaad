"""Output schemas of every AI function. The LLM must return JSON matching one of these."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PatchOpOut(Out):
    op: Literal["add", "replace", "remove"]
    path: str
    value: Any = None


class ExtractOut(Out):
    """interviewer.extract: what she said, as JSON Patch ops on her state."""
    understood: bool
    ops: list[PatchOpOut] = Field(default_factory=list, max_length=20)
    quote: str | None = Field(default=None, description="the words of hers each value came from")


class AskOut(Out):
    """interviewer.ask: one short question in her language."""
    question: str = Field(min_length=1, max_length=300)
    example: str | None = Field(default=None, max_length=200)


class IntentOut(Out):
    """router.intent: what kind of thing she said."""
    intent: Literal["answer", "change", "ledger", "question", "command"]
    command: Literal["hisaab", "badlo", "suno", "wapas"] | None = None


class SectionOut(Out):
    heading: str = Field(min_length=1, max_length=120)
    body: str = Field(min_length=1, max_length=2500)


class AssetTextOut(Out):
    """builder.{asset}: prose with {{placeholders}} where numbers go; no digits."""
    title: str = Field(min_length=1, max_length=120)
    headline: str = Field(min_length=1, max_length=300)
    sections: list[SectionOut] = Field(min_length=1, max_length=8)


class CatalogItemOut(Out):
    product_id: str
    description: str = Field(min_length=1, max_length=300)


class CatalogOut(Out):
    """builder.catalog: a line per product and a WhatsApp message."""
    items: list[CatalogItemOut]
    whatsapp_text: str = Field(min_length=1, max_length=1500)


class ClaimOut(Out):
    text: str
    verdict: Literal["supported", "unsupported", "guess_labelled"]
    fact_id: str | None = None


class JudgeOut(Out):
    """checker.judge: every market claim in an asset and whether a given fact supports it."""
    claims: list[ClaimOut] = Field(default_factory=list)


class LedgerDraftOut(Out):
    """ledger.extract_*: one day's sales."""
    date: str | None = Field(default=None, description="YYYY-MM-DD if she named a day, else null")
    units: dict[str, int] = Field(default_factory=dict)
    sales_paise: int | None = Field(default=None, ge=0)
    expenses_paise: int | None = Field(default=None, ge=0)
    confidence: dict[str, float] = Field(default_factory=dict)


class TranslateOut(Out):
    text: str
