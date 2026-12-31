"""Load the configured clients. Defaults are the offline fakes."""
from __future__ import annotations

import importlib
import os
from typing import Any

from .llm import LLMClient
from .speech import SpeechClient


def _load(spec: str) -> Any:
    module_name, _, attr = spec.partition(":")
    if not attr:
        raise ValueError(f"expected 'module:factory', got {spec!r}")
    factory = getattr(importlib.import_module(module_name), attr)
    return factory()


def load_llm(spec: str | None = None) -> LLMClient:
    spec = spec or os.environ.get("FF_LLM_CLIENT", "ff.providers.fake_llm:FakeLLM")
    client = _load(spec)
    if not isinstance(client, LLMClient):
        raise TypeError(f"{spec} did not return an object with complete(request)")
    return client


def load_speech(spec: str | None = None) -> SpeechClient:
    spec = spec or os.environ.get("FF_SPEECH_CLIENT", "ff.providers.fake_speech:FakeSpeech")
    client = _load(spec)
    if not isinstance(client, SpeechClient):
        raise TypeError(f"{spec} did not return an object with stt() and tts()")
    return client
