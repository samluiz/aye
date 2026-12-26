"""Streaming microphone recorder with live RMS/peak levels."""

from __future__ import annotations

import sys
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import sounddevice as sd
import soundfile as sf

from vox2ai.audio_input import start_input_stream
from vox2ai.errors import AudioError, NoSpeechError


@dataclass(frozen=True)
class RecordedAudio:
    path: Path
    duration_seconds: float
    rms: float


@dataclass(frozen=True)
class AudioLevel:
    rms: float
    peak: float


def compute_rms(audio: np.ndarray) -> float:
    if audio.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(audio.astype(np.float64) ** 2)))


class StreamingRecorder:
    """Non-blocking microphone recorder emitting live audio levels (~25 Hz)."""

    def __init__(
        self,
        sample_rate: int = 16000,
        min_duration_seconds: float = 0.5,
        min_rms: float = 0.003,
        input_device: str = "",
        prefix: bytes = b"",
        on_audio_level: Callable[[AudioLevel], None] | None = None,
    ) -> None:
        self._prefix = prefix
        self._sample_rate = sample_rate
        self._min_duration = min_duration_seconds
        self._min_rms = min_rms
        self._input_device = input_device
        self._on_audio_level = on_audio_level
        self._frames: list[np.ndarray] = []
        self._level_frames: list[np.ndarray] = []
        self._level_samples = 0
        self._stream: sd.InputStream | None = None
        self._lock = threading.Lock()

    def start(self) -> None:
        with self._lock:
            if self._stream is not None:
                raise AudioError("Recording session already active.")
            self._frames.clear()
            if self._prefix:
                # The interruption detector supplies mono float32 at 16 kHz.
                samples = np.frombuffer(self._prefix, dtype=np.float32)
                if self._sample_rate != 16000:
                    samples = np.interp(
                        np.arange(0, len(samples), 16000 / self._sample_rate),
                        np.arange(len(samples)),
                        samples,
                    ).astype(np.float32)
                self._frames.append(samples[:, None])
                self._prefix = b""
            self._level_frames.clear()
            self._level_samples = 0
            try:
                self._stream = start_input_stream(
                    sample_rate=self._sample_rate,
                    channels=1,
                    dtype="float32",
                    callback=self._callback,
                    device=self._input_device,
                )
            except sd.PortAudioError as exc:
                self._stream = None
                raise AudioError(f"Could not open audio input stream: {exc}") from exc

    def _callback(
        self,
        indata: np.ndarray,
        _frames_count: int,
        _time_info: object,
        status: sd.CallbackFlags,
    ) -> None:
        if status:
            print(f"Audio warning: {status}", file=sys.stderr)
        copied = indata.copy()
        self._frames.append(copied)
        self._level_frames.append(copied)
        self._level_samples += copied.shape[0]
        if self._level_samples >= self._sample_rate // 25:
            recent = np.concatenate(self._level_frames, axis=0)
            self._level_frames.clear()
            self._level_samples = 0
            if self._on_audio_level is not None:
                rms_val = float(np.sqrt(np.mean(recent**2)))
                peak_val = float(np.max(np.abs(recent)))
                self._on_audio_level(AudioLevel(rms=rms_val, peak=peak_val))

    def recent(self, seconds: float) -> np.ndarray:
        """Return the latest mono samples without stopping the recording."""
        wanted = int(seconds * self._sample_rate)
        frames: list[np.ndarray] = []
        for frame in reversed(self._frames.copy()):
            frames.append(frame)
            wanted -= len(frame)
            if wanted <= 0:
                break
        if not frames:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(frames[::-1])[:, 0][-int(seconds * self._sample_rate) :]

    def stop(self) -> RecordedAudio:
        with self._lock:
            if self._stream is None:
                raise AudioError("No active recording session to stop.")
            self._stream.stop()
            self._stream.close()
            self._stream = None
            frames = self._frames
            self._frames = []

        if not frames:
            raise NoSpeechError("No audio was captured. Try again.")

        audio = np.concatenate(frames, axis=0)
        rms = compute_rms(audio)
        duration = audio.shape[0] / self._sample_rate

        if duration < self._min_duration:
            raise NoSpeechError("That was too short. Try again.")
        if rms < self._min_rms:
            raise NoSpeechError(
                f"Audio too quiet (RMS {rms:.5f}). Speak louder or choose another mic in Settings."
            )

        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            tmp_path = Path(f.name)
        sf.write(str(tmp_path), audio, self._sample_rate)
        return RecordedAudio(path=tmp_path, duration_seconds=duration, rms=rms)

    def cancel(self) -> None:
        with self._lock:
            if self._stream is not None:
                self._stream.stop()
                self._stream.close()
                self._stream = None
            self._frames.clear()
            self._level_frames.clear()
            self._level_samples = 0
