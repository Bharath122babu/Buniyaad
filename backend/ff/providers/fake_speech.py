"""Offline speech fake. Deterministic, no network.

stt: a real recording cannot be transcribed offline, so the fake accepts
UTF-8 text sent as the "audio" body (what the demo and the tests do) and
returns it with full confidence. Anything that is not valid UTF-8 text
comes back empty with confidence 0, which makes the app ask her to repeat
or type, exactly as a failed recognition would.

tts: returns a short silent WAV whose length grows with the text, so the
frontend's audio pipeline runs end to end. The browser's own speech
synthesis reads the text aloud in the demo when the audio is silent.
"""
from __future__ import annotations

import io
import struct
import wave

from .speech import Audio, Lang, Transcript

FAKE_AUDIO_PREFIX = b"FAKE-SPEECH:"


class FakeSpeech:
    def stt(self, audio: bytes, mime: str, lang_hint: Lang) -> Transcript:
        data = audio[len(FAKE_AUDIO_PREFIX):] if audio.startswith(FAKE_AUDIO_PREFIX) else audio
        try:
            text = data.decode("utf-8").strip()
        except UnicodeDecodeError:
            return Transcript("", lang_hint, 0.0)
        if not text or any(ord(c) < 9 for c in text):
            return Transcript("", lang_hint, 0.0)
        lang: Lang = "hi" if any("\u0900" <= c <= "\u097f" for c in text) else lang_hint
        return Transcript(text, lang, 1.0)

    def tts(self, text: str, lang: Lang, speed: float = 1.0) -> Audio:
        rate = 8000
        seconds = min(10.0, max(0.3, len(text) / 15.0 / max(speed, 0.1)))
        frames = int(rate * seconds)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(struct.pack("<h", 0) * frames)
        return Audio(buf.getvalue(), "audio/wav")
