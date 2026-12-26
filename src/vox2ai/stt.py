"""Local speech-to-text transcription using faster-whisper."""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import soundfile as sf

if TYPE_CHECKING:
    from faster_whisper import WhisperModel

from vox2ai.errors import NoSpeechError

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

_SAMPLE_RATE = 16000
# Short phrases are often misdetected. Below this, prefer the language spoken before.
_CONFIDENT_LANGUAGE = 0.75
_MODEL_LOCK = threading.Lock()
_VAD_PARAMS = {"min_silence_duration_ms": 500}


@dataclass(frozen=True)
class TranscriptionResult:
    raw_text: str
    language: str | None = None


@lru_cache(maxsize=2)
def _load_model(model_name: str) -> WhisperModel:
    from faster_whisper import WhisperModel

    return WhisperModel(model_name, device="cpu", compute_type="int8")


def load_model(model_name: str) -> WhisperModel:
    """Load a model once. Safe to call early, while the user is still speaking."""
    with _MODEL_LOCK:
        return _load_model(model_name)


def last_speech_age(samples: np.ndarray, rate: int) -> float | None:
    """Return seconds since speech ended in *samples*, or None without speech."""
    from faster_whisper.vad import get_speech_timestamps

    audio = _resample(samples, rate)
    speech = get_speech_timestamps(
        audio, threshold=0.5, min_speech_duration_ms=160, speech_pad_ms=0
    )
    return (len(audio) - speech[-1]["end"]) / _SAMPLE_RATE if speech else None


def _resample(mono: np.ndarray, rate: int) -> np.ndarray:
    if rate != _SAMPLE_RATE and mono.size:
        positions = np.arange(0, mono.size, rate / _SAMPLE_RATE)
        mono = np.interp(positions, np.arange(mono.size), mono)
    return np.asarray(mono, dtype=np.float32)


def _read_audio(path: Path) -> np.ndarray:
    """Load a recording as the 16 kHz mono samples Whisper expects.

    Passing samples avoids faster-whisper's file decoder, which breaks on PyAV 19.
    """
    samples, rate = sf.read(path, dtype="float32", always_2d=True)
    return _resample(samples.mean(axis=1), rate)


def transcribe_audio(
    audio_path: Path,
    model_name: str = "small",
    language: str = "auto",
    previous_language: str | None = None,
) -> TranscriptionResult:
    """Transcribe a WAV file using faster-whisper."""
    model = load_model(model_name)
    audio = _read_audio(audio_path)
    lang_arg = None if not language or language == "auto" else language

    def run(selected: str | None) -> Any:
        return model.transcribe(
            audio,
            language=selected,
            vad_filter=True,
            vad_parameters=_VAD_PARAMS,
            condition_on_previous_text=False,
            no_speech_threshold=0.65,
            log_prob_threshold=-1.0,
            compression_ratio_threshold=2.4,
        )

    segments, info = run(lang_arg)
    if (
        lang_arg is None
        and previous_language
        and info.language != previous_language
        and info.language_probability < _CONFIDENT_LANGUAGE
    ):
        # Segments are lazy, so nothing was transcribed in the wrong language yet.
        lang_arg = previous_language
        segments, _ = run(lang_arg)
    text = " ".join(segment.text.strip() for segment in segments).strip()
    if not text:
        raise NoSpeechError("Didn't catch any speech. Try again.")

    detected_lang = lang_arg or info.language
    return TranscriptionResult(raw_text=text, language=detected_lang)
