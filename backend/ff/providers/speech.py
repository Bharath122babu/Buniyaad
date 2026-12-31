"""The speech interface (design v3, B11): speech-to-text and text-to-speech."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

Lang = Literal["hi", "en"]


@dataclass(frozen=True)
class Transcript:
    text: str
    lang: Lang
    confidence: float            # 0..1; below 0.6 the app asks her to repeat


@dataclass(frozen=True)
class Audio:
    data: bytes
    mime: str                    # e.g. "audio/ogg; codecs=opus" or "audio/wav"


@runtime_checkable
class SpeechClient(Protocol):
    def stt(self, audio: bytes, mime: str, lang_hint: Lang) -> Transcript: ...
    def tts(self, text: str, lang: Lang, speed: float = 1.0) -> Audio: ...
