"""Local speech-to-text transcription.

Parakeet is the default. It understands 25 European languages, detects which one is spoken
and takes about half a second on a laptop CPU. Whisper is slower and covers the others.
"""

from __future__ import annotations

import os
import re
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
PARAKEET = "parakeet"
_PARAKEET_MODEL = "nemo-parakeet-tdt-0.6b-v3"
_PARAKEET_LANGUAGES = (
    "bg hr cs da nl en et fi fr de el hu it lv lt mt pl pt ro sk sl es sv ru uk"  # Codes.
)
_THREADS = 3
_COMMON_WORDS = {
    "pt": "o os um uma e é não que de do da em no na por para com eu você me meu minha está isso "
    "qual quais quem onde quando como abre abra abrir oi olá sim obrigado são faz",
    "en": "the a an and is are not that of to in on for with i you me my it this what which who "
    "where when how open hi hello yes thanks do does can please",
    "es": "el los una y es no que de del en por para con yo tú me mi está esto cuál quién dónde "
    "cuándo cómo abre abrir hola sí gracias son hace",
    "fr": "le les un une et est ne pas que de du en dans pour avec je tu vous me mon ma ce quel "
    "qui où quand comment ouvre bonjour oui merci",
    "de": "der die das ein eine und ist nicht dass von zu in auf für mit ich du mir mein was wer "
    "wo wann wie öffne hallo ja danke",
    "it": "il lo gli una e è non che di del in per con io tu mi mio mia questo quale chi dove "
    "quando come apri ciao sì grazie sono",
}
# A sentence that stops at one of these words is not finished.
_CONNECTING_WORDS = (
    "e ou que de do da dos das em no na nos nas para pra por com o a os as um uma mas porque "
    "se meu minha ao à and or that of to in on for with the an but because if my y el la los "
    "las un una del en con pero si et le les une des dans pour avec und der die ein eine zu "
    "mit il lo gli di per ma "
)
_VAD_PARAMS = {"min_silence_duration_ms": 500, "threshold": 0.35}
_RUMBLE_HZ = 150


@dataclass(frozen=True)
class TranscriptionResult:
    raw_text: str
    language: str | None = None


@lru_cache(maxsize=2)
def _load_model(model_name: str) -> WhisperModel:
    from faster_whisper import WhisperModel

    return WhisperModel(model_name, device="cpu", compute_type="int8")


def _whisper(model_name: str) -> WhisperModel:
    with _MODEL_LOCK:
        return _load_model(model_name)


@lru_cache(maxsize=1)
def _load_parakeet() -> Any:
    import onnx_asr
    import onnxruntime

    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = _THREADS
    return onnx_asr.load_model(
        _PARAKEET_MODEL,
        quantization="int8",
        sess_options=options,
        providers=["CPUExecutionProvider"],
    )


def _parakeet() -> Any:
    with _MODEL_LOCK:
        return _load_parakeet()


def _model_for(model_name: str, language: str) -> str:
    supported = language in ("", "auto") or language.split("-")[0] in _PARAKEET_LANGUAGES.split()
    return "small" if model_name == PARAKEET and not supported else model_name


def load_model(model_name: str = PARAKEET, language: str = "auto") -> None:
    """Load a model once. Safe to call early, while the user is still speaking."""
    name = _model_for(model_name, language)
    if name == PARAKEET:
        _parakeet()
    else:
        _whisper(name)


def sounds_finished(text: str) -> bool:
    """Tell a complete request from a pause in the middle of one.

    The recognizer ends almost anything with a period, so the last word matters more.
    """
    words = re.findall(r"\w+", text.lower())
    complete = text.endswith((".", "!", "?")) and not text.endswith("..")
    return complete and (
        len(words) == 1 or bool(words) and words[-1] not in _CONNECTING_WORDS.split()
    )


def guess_language(text: str, previous: str | None = None) -> str | None:
    """Recognize the language from common words. Keep *previous* when unsure."""
    words = re.findall(r"\w+", text.lower())
    scores = {
        language: sum(word in common.split() for word in words)
        for language, common in _COMMON_WORDS.items()
    }
    best = max(scores.values())
    if not best or (previous and scores.get(previous) == best):
        return previous
    return next(language for language, score in scores.items() if score == best)


def last_speech_age(samples: np.ndarray, rate: int, *, talking: bool = False) -> float | None:
    """Return seconds since speech ended in *samples*, or None without speech.

    Pass talking=True once speech has started. Quiet words then count too, so that
    a soft voice in a noisy room is not cut off in the middle of a sentence.
    """
    from faster_whisper.vad import get_speech_timestamps

    audio = _remove_rumble(_resample(samples, rate))
    speech = get_speech_timestamps(
        audio,
        threshold=0.25 if talking else 0.5,
        neg_threshold=0.1 if talking else 0.35,
        min_speech_duration_ms=160,
        min_silence_duration_ms=100,  # The default of 2 s reports the end far too late.
        speech_pad_ms=0,
    )
    return (len(audio) - speech[-1]["end"]) / _SAMPLE_RATE if speech else None


def _resample(mono: np.ndarray, rate: int) -> np.ndarray:
    if rate != _SAMPLE_RATE and mono.size:
        positions = np.arange(0, mono.size, rate / _SAMPLE_RATE)
        mono = np.interp(positions, np.arange(mono.size), mono)
    return np.asarray(mono, dtype=np.float32)


def _remove_rumble(audio: np.ndarray) -> np.ndarray:
    """Cut fan and handling noise below speech, which hides quiet words from the VAD."""
    if not audio.size:
        return audio
    spectrum = np.fft.rfft(audio)
    frequencies = np.fft.rfftfreq(audio.size, 1 / _SAMPLE_RATE)
    gain = 1 / np.sqrt(1 + (_RUMBLE_HZ / np.maximum(frequencies, 1e-3)) ** 8)
    return np.asarray(np.fft.irfft(spectrum * gain, audio.size), dtype=np.float32)


def _transcribe_parakeet(
    audio: np.ndarray, language: str, previous_language: str | None
) -> TranscriptionResult:
    from faster_whisper.vad import get_speech_timestamps

    spoken = get_speech_timestamps(audio, threshold=0.35, speech_pad_ms=400)
    text = ""
    if spoken:
        audio = audio[spoken[0]["start"] : spoken[-1]["end"]]
        text = str(_parakeet().recognize(audio, sample_rate=_SAMPLE_RATE)).strip()
    if not re.search(r"\w", text):
        raise NoSpeechError("Didn't catch any speech. Try again.")
    if language in ("", "auto"):
        return TranscriptionResult(text, guess_language(text, previous_language))
    return TranscriptionResult(text, language)


def transcribe_audio(
    audio_path: Path,
    model_name: str = PARAKEET,
    language: str = "auto",
    previous_language: str | None = None,
) -> TranscriptionResult:
    """Transcribe a WAV file."""
    samples, rate = sf.read(audio_path, dtype="float32", always_2d=True)
    return transcribe_samples(samples.mean(axis=1), rate, model_name, language, previous_language)


def transcribe_samples(
    samples: np.ndarray,
    rate: int,
    model_name: str = PARAKEET,
    language: str = "auto",
    previous_language: str | None = None,
) -> TranscriptionResult:
    """Transcribe mono samples. Raises NoSpeechError when nothing was said."""
    audio = _remove_rumble(_resample(samples, rate))
    name = _model_for(model_name, language)
    if name == PARAKEET:
        return _transcribe_parakeet(audio, language, previous_language)
    model = _whisper(name)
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
