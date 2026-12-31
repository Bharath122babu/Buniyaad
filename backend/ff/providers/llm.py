"""The LLM interface (design v3, B7). One method, JSON in and JSON out.

Every LLM use in Founders Factory is a typed function (see ff/ai/functions.py)
that builds an `LLMRequest`, sends it through this interface, and validates
the returned JSON against a Pydantic schema, retrying once with the
validator's error. Your client only has to turn a request into text.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

Tier = Literal["strong", "cheap", "small"]


@dataclass(frozen=True)
class Message:
    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True)
class LLMRequest:
    function: str                      # e.g. "interviewer.extract"; useful for routing and logs
    tier: Tier                         # map tiers to models in your client
    messages: list[Message]
    json_schema: dict[str, Any]        # the output must be a JSON object matching this schema
    max_output_tokens: int = 1500
    timeout_s: float = 30.0
    temperature: float = 0.0
    images: list[bytes] = field(default_factory=list)  # only ledger.extract_photo sends one
    context: dict[str, Any] = field(default_factory=dict)  # structured input, for fakes and tracing


@dataclass(frozen=True)
class LLMResponse:
    text: str                          # a JSON object as text
    input_tokens: int = 0
    output_tokens: int = 0
    model: str = ""


class LLMError(Exception):
    """Raise this (or let any exception escape) when the provider fails; the caller retries."""


@runtime_checkable
class LLMClient(Protocol):
    def complete(self, request: LLMRequest) -> LLMResponse: ...
