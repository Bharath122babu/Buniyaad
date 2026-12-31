"""Template for your own clients. Copy this file, fill in the two marked spots, and point
FF_LLM_CLIENT / FF_SPEECH_CLIENT at your factories, for example:

    FF_LLM_CLIENT=examples.template_client:make_llm
    FF_SPEECH_CLIENT=examples.template_client:make_speech

Keep keys out of code: read them from environment variables you set yourself.
"""
from __future__ import annotations

import os

from ff.providers.llm import LLMError, LLMRequest, LLMResponse
from ff.providers.speech import Audio, Lang, Transcript


class MyLLM:
    """Turn an LLMRequest into one JSON object as text."""

    def __init__(self) -> None:
        # Map the three tiers to models however you like.
        self.models = {
            "strong": os.environ.get("MY_MODEL_STRONG", ""),
            "cheap": os.environ.get("MY_MODEL_CHEAP", ""),
            "small": os.environ.get("MY_MODEL_SMALL", ""),
        }

    def complete(self, request: LLMRequest) -> LLMResponse:
        model = self.models[request.tier]
        # request.messages: system prompt, then a user message holding "DATA:" + JSON.
        # request.json_schema: the reply must be one JSON object matching it. Use your provider's
        #   JSON or structured-output mode if it has one; the app validates and repairs either way.
        # request.images: one JPEG for ledger.extract_photo, empty otherwise.
        # request.timeout_s, request.max_output_tokens, request.temperature: pass them through.
        raise LLMError(f"fill in MyLLM.complete for {request.function} on {model or 'your model'}")
        # return LLMResponse(text=reply_text, input_tokens=n_in, output_tokens=n_out, model=model)


class MySpeech:
    def stt(self, audio: bytes, mime: str, lang_hint: Lang) -> Transcript:
        # audio is what the browser recorded (usually audio/webm; codecs=opus).
        # Return confidence in 0..1; below 0.6 the app asks her to say it again.
        raise NotImplementedError("fill in MySpeech.stt")

    def tts(self, text: str, lang: Lang, speed: float = 1.0) -> Audio:
        # Return audio the browser can play, for example audio/mpeg, audio/ogg or audio/wav.
        raise NotImplementedError("fill in MySpeech.tts")


def make_llm() -> MyLLM:
    return MyLLM()


def make_speech() -> MySpeech:
    return MySpeech()
