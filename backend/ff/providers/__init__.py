"""Pluggable model and speech providers.

Founders Factory never imports a vendor SDK. It talks to two small
interfaces, `LLMClient` and `SpeechClient`, and ships deterministic fakes
so the whole system runs and tests pass with no API key. To use a real
provider, implement the interface in your own module and point the
FF_LLM_CLIENT / FF_SPEECH_CLIENT environment variables at a factory:

    FF_LLM_CLIENT=my_clients:make_llm
    FF_SPEECH_CLIENT=my_clients:make_speech

See README.md, "Plug in your own AI client".
"""
from .llm import LLMClient, LLMRequest, LLMResponse, Message, Tier
from .registry import load_llm, load_speech
from .speech import SpeechClient, Transcript

__all__ = [
    "LLMClient", "LLMRequest", "LLMResponse", "Message", "SpeechClient", "Tier", "Transcript",
    "load_llm", "load_speech",
]
