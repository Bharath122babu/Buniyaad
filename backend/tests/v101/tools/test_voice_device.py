"""The voice device: a clear answer when faster-whisper is absent, and the transcript shape with a fake model."""
from __future__ import annotations

import sys
import types
from types import SimpleNamespace

import pytest

from ff.devices.voice import VoiceUnavailable, WhisperTranscriber
from ff.tools.spec import ToolError


@pytest.fixture
def no_whisper(monkeypatch):
    monkeypatch.setattr("importlib.util.find_spec", lambda name, *a: None if name == "faster_whisper" else object())


def test_unavailable_without_faster_whisper(no_whisper, tmp_path):
    ok, reason = WhisperTranscriber.available()
    assert not ok and "pip install faster-whisper" in reason
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"RIFF....")
    with pytest.raises(VoiceUnavailable, match="not installed"):
        WhisperTranscriber().transcribe(audio)


@pytest.fixture
def fake_whisper(monkeypatch):
    created = []

    class WhisperModel:
        def __init__(self, name, device, compute_type):
            created.append((name, device, compute_type))

        def transcribe(self, source, language=None, vad_filter=False, beam_size=5):
            segs = [SimpleNamespace(start=0.0, end=1.2, text=" नमस्ते "), SimpleNamespace(start=1.2, end=2.5,
                                                                                          text=" hello there")]
            return iter(segs), SimpleNamespace(language=language or "hi", language_probability=0.91, duration=2.5)

    module = types.ModuleType("faster_whisper")
    module.WhisperModel = WhisperModel
    monkeypatch.setitem(sys.modules, "faster_whisper", module)
    monkeypatch.setattr("importlib.util.find_spec", lambda name, *a: object())
    return created


def test_transcribe_with_fake_model(fake_whisper, tmp_path):
    audio = tmp_path / "a.webm"
    audio.write_bytes(b"\x1aE\xdf\xa3")
    t = WhisperTranscriber(env={"FF_WHISPER_MODEL": "base", "FF_WHISPER_DEVICE": "cpu"})
    out = t.transcribe(audio)
    assert out["text"] == "नमस्ते hello there" and out["language"] == "hi" and out["duration_s"] == 2.5
    assert out["segments"][1] == {"start": 1.2, "end": 2.5, "text": "hello there"}
    t.transcribe(b"raw-bytes", language="en")
    assert fake_whisper == [("base", "cpu", "int8")]     # the model is loaded once


def test_input_checks(fake_whisper, tmp_path):
    t = WhisperTranscriber()
    with pytest.raises(ToolError, match="language must be"):
        t.transcribe(b"x", language="fr")
    with pytest.raises(ToolError, match="no audio file"):
        t.transcribe(tmp_path / "missing.wav")
    with pytest.raises(ToolError, match="larger than 50 MB"):
        t.transcribe(b"\0" * 50_000_001)


def test_model_load_failure_is_reported(monkeypatch):
    module = types.ModuleType("faster_whisper")

    def boom(*a, **k):
        raise OSError("model files missing")
    module.WhisperModel = boom
    monkeypatch.setitem(sys.modules, "faster_whisper", module)
    monkeypatch.setattr("importlib.util.find_spec", lambda name, *a: object())
    with pytest.raises(VoiceUnavailable, match="could not be loaded: OSError: model files missing"):
        WhisperTranscriber().transcribe(b"x")
