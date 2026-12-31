"""Voice device: optional offline speech to text with a local Whisper model (faster-whisper), English and Hindi.

The desktop voice extra installs this package. For a manual installation, ``pip install faster-whisper`` adds it, and its first use downloads the
model (``tiny`` is about 75 MB; ``FF_WHISPER_MODEL`` picks another size or a local model folder). Without it
:meth:`WhisperTranscriber.available` says why, and :meth:`transcribe` raises :class:`VoiceUnavailable`; the
browser's own speech recognition is the fallback. The founder's audio never leaves this computer on this path.

Settings: ``FF_WHISPER_MODEL`` (default ``tiny``), ``FF_WHISPER_DEVICE`` (``cpu``, ``cuda`` or ``auto``; default
``cpu``), ``FF_WHISPER_COMPUTE`` (default ``int8``, the cheapest on a CPU). This is a device for the founder's
voice (the T key), not an agent tool, so it exports no ToolSpec.
"""
from __future__ import annotations

import importlib
import importlib.util
import os
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ff.tools.spec import ToolError

LANGUAGES = ("en", "hi")
MAX_AUDIO_BYTES = 50_000_000
MAX_SECONDS = 600


class VoiceUnavailable(ToolError):
    """Local speech to text is not installed or not usable here."""


class WhisperTranscriber:
    def __init__(self, *, model: str | None = None, device: str | None = None, compute_type: str | None = None,
                 env: Mapping[str, str] | None = None):
        e = os.environ if env is None else env
        self.model_name = model or e.get("FF_WHISPER_MODEL", "").strip() or "tiny"
        self.device = device or e.get("FF_WHISPER_DEVICE", "").strip() or "cpu"
        self.compute_type = compute_type or e.get("FF_WHISPER_COMPUTE", "").strip() or "int8"
        self._model: Any = None
        self._lock = threading.Lock()

    @staticmethod
    def available() -> tuple[bool, str | None]:
        if importlib.util.find_spec("faster_whisper") is None:
            return False, ("local speech to text is not installed (pip install faster-whisper; the first use "
                           "downloads the Whisper model)")
        return True, None

    def _load(self) -> Any:
        ok, reason = self.available()
        if not ok:
            raise VoiceUnavailable(reason)
        with self._lock:
            if self._model is None:
                module = importlib.import_module("faster_whisper")
                try:
                    self._model = module.WhisperModel(self.model_name, device=self.device,
                                                      compute_type=self.compute_type)
                except Exception as e:   # noqa: BLE001 - a missing model or a bad device setting is reported
                    raise VoiceUnavailable(f"the Whisper model {self.model_name!r} could not be loaded: "
                                           f"{type(e).__name__}: {e}") from None
            return self._model

    def transcribe(self, audio: str | Path | bytes, language: str | None = None) -> dict[str, Any]:
        """{"text", "language", "language_probability", "duration_s", "segments": [{start, end, text}]}.

        ``audio`` is a file path or the bytes of an audio file (wav, webm, ogg, mp3, m4a: whatever ffmpeg reads,
        which faster-whisper bundles through PyAV). ``language`` is "en", "hi" or None to detect it."""
        if language is not None and language not in LANGUAGES:
            raise ToolError(f"language must be one of {', '.join(LANGUAGES)} or left out")
        if isinstance(audio, (bytes, bytearray)):
            if len(audio) > MAX_AUDIO_BYTES:
                raise ToolError("the recording is larger than 50 MB")
            import io
            source: Any = io.BytesIO(bytes(audio))
        else:
            path = Path(audio)
            if not path.is_file():
                raise ToolError(f"no audio file at {path.name}")
            if path.stat().st_size > MAX_AUDIO_BYTES:
                raise ToolError("the recording is larger than 50 MB")
            source = str(path)
        model = self._load()
        try:
            segments, info = model.transcribe(source, language=language, vad_filter=True, beam_size=1)
            parts = []
            for seg in segments:
                if seg.end > MAX_SECONDS:
                    break
                parts.append({"start": round(float(seg.start), 2), "end": round(float(seg.end), 2),
                              "text": seg.text.strip()})
        except Exception as e:   # noqa: BLE001 - undecodable audio and model errors become a readable error
            raise ToolError(f"the recording could not be transcribed: {type(e).__name__}: {e}") from None
        return {"text": " ".join(p["text"] for p in parts if p["text"]).strip(),
                "language": getattr(info, "language", language),
                "language_probability": round(float(getattr(info, "language_probability", 0.0) or 0.0), 3),
                "duration_s": round(float(getattr(info, "duration", 0.0) or 0.0), 2), "segments": parts,
                "engine": f"faster-whisper ({self.model_name}, {self.device})"}


__all__ = ["LANGUAGES", "VoiceUnavailable", "WhisperTranscriber"]
