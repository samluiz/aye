"""Local, cancellable speech output without startup-time model loading.

Uses Piper when VOX2AI_PIPER_MODEL points to an installed .onnx voice
(with its .onnx.json sidecar) and paplay/aplay is installed. Otherwise uses
espeak-ng. No voices are downloaded. Piper's voice determines its language;
choose a matching model when using this optional natural speech backend.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar

from vox2ai.errors import AudioError

if TYPE_CHECKING:
    from numpy import float32
    from numpy.typing import NDArray

_T = TypeVar("_T")
_LOG = logging.getLogger(__name__)
_SAMPLE_RATE = 16000
_BLOCK = 1024


def _piper() -> tuple[str, Path, str] | None:
    model_name = os.environ.get("VOX2AI_PIPER_MODEL", "").strip()
    executable = shutil.which("piper")
    player = shutil.which("paplay") or shutil.which("aplay")
    if not model_name or not executable or not player:
        return None
    model = Path(model_name).expanduser()
    if not model.is_file() or not Path(str(model) + ".json").is_file():
        return None
    return executable, model, player


def available() -> bool:
    """Check installed backends without loading models or opening audio devices."""
    return _piper() is not None or shutil.which("espeak-ng") is not None


def _voice(language: str) -> str:
    voice = language.strip().lower().replace("_", "-")
    if voice in ("", "auto") or not re.fullmatch(r"[a-z]{2,3}(?:-[a-z0-9]+)*", voice):
        return "en"
    return voice


async def _settle(task: asyncio.Future[_T]) -> _T:
    # Repeated cancellation must not abandon a child process during cleanup.
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            continue
    return task.result()


async def _terminate(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            process.terminate()
        try:
            await asyncio.wait_for(process.wait(), timeout=0.5)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
    await process.wait()


async def _run(*args: str, text: str | None = None) -> None:
    spawning = asyncio.create_task(
        asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.PIPE if text is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
    )
    process: asyncio.subprocess.Process | None = None
    try:
        process = await asyncio.shield(spawning)
        await process.communicate(None if text is None else text.encode("utf-8"))
        if process.returncode != 0:
            raise AudioError(f"Local speech command failed with exit code {process.returncode}.")
    except asyncio.CancelledError:
        # Cancellation can arrive while subprocess creation is still in flight.
        with contextlib.suppress(OSError):
            process = await _settle(spawning)
            await _settle(asyncio.create_task(_terminate(process)))
        raise
    except OSError as exc:
        raise AudioError(f"Could not run local speech output: {exc}") from exc
    finally:
        if process is not None and process.returncode is None:
            await _settle(asyncio.create_task(_terminate(process)))


def _speakable(text: str) -> str:
    """Drop Markdown that a synthesizer would read out symbol by symbol."""
    text = re.sub(r"```.*?(```|\Z)", " ", text, flags=re.DOTALL)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"^\s*(#{1,6}|>|[-*+])\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"[*`|#~]+|(?<!\w)_+|_+(?!\w)", "", text)
    return text.strip()


async def speak(text: str, language: str) -> None:
    """Speak locally; cancel and await the task to stop output before recording.

    Calls are independent: the caller must serialize playback and keep the
    microphone closed until this coroutine completes. Raises AudioError when
    no usable backend is present or playback fails.
    """
    text = _speakable(text)
    if not text:
        return
    natural = _piper()
    if natural is not None:
        executable, model, player = natural
        try:
            with tempfile.TemporaryDirectory(prefix="vox2ai-speech-") as directory:
                output = str(Path(directory) / "speech.wav")
                await _run(executable, "--model", str(model), "--output_file", output, text=text)
                await _run(player, output)
            return
        except AudioError:
            _LOG.warning("Piper speech failed; trying espeak-ng", exc_info=True)

    fallback = shutil.which("espeak-ng")
    if fallback is None:
        raise AudioError("Local speech unavailable. Install espeak-ng or configure a Piper voice.")
    await _run(fallback, "-v", _voice(language), "--stdin", text=text)


async def _render(text: str, language: str, output: Path) -> str:
    natural = _piper()
    if natural is not None:
        executable, model, piper_player = natural
        try:
            await _run(executable, "--model", str(model), "--output_file", str(output), text=text)
            return piper_player
        except AudioError:
            _LOG.warning("Piper speech failed; trying espeak-ng", exc_info=True)

    fallback = shutil.which("espeak-ng")
    player = shutil.which("paplay") or shutil.which("aplay")
    if not fallback or not player:
        raise AudioError("Interruptible speech needs a WAV synthesis and playback backend.")
    await _run(fallback, "-v", _voice(language), "-w", str(output), "--stdin", text=text)
    return player


def _prepare_detector(output: Path) -> NDArray[float32]:
    import numpy as np
    import soundfile as sf
    from faster_whisper.vad import get_vad_model

    wav, rate = sf.read(output, dtype="float32", always_2d=True)
    if not len(wav):
        raise AudioError("Speech synthesis produced an empty WAV.")
    get_vad_model()  # Warm up the bundled local VAD before opening the microphone.
    mono = wav.mean(axis=1)
    samples = np.interp(np.arange(0, len(mono), rate / _SAMPLE_RATE), np.arange(len(mono)), mono)
    return np.asarray(samples, dtype=np.float32)


def _matches_echo(block: NDArray[float32], reference: NDArray[float32], offset: int) -> bool:
    import numpy as np

    mic = block - block.mean()
    # Playback can start late due to process launch, output buffering and acoustic delay.
    # Include partial blocks at the leading and trailing edges of the WAV.
    lo = max(-len(mic) + 1, offset - int(0.8 * _SAMPLE_RATE))
    hi = min(len(reference) + len(mic) - 1, offset + int(0.1 * _SAMPLE_RATE) + len(mic))
    if hi - lo < len(mic):
        return False
    candidates = np.pad(
        reference[max(0, lo) : min(len(reference), hi)],
        (max(0, -lo), max(0, hi - len(reference))),
    )
    energy = np.dot(mic, mic)
    if energy <= 0:
        return False
    sums = np.cumsum(np.pad(candidates, (1, 0)), dtype=np.float64)
    powers = np.cumsum(np.pad(candidates**2, (1, 0)), dtype=np.float64)
    width = len(mic)
    variance = powers[width:] - powers[:-width] - (sums[width:] - sums[:-width]) ** 2 / width
    correlation = np.correlate(candidates, mic)
    return bool(np.any(correlation**2 > 0.60**2 * energy * np.maximum(variance, 1e-8)))


async def _play_monitored(
    player: str, output: Path, device: str, reference: NDArray[float32], prefix: bytearray | None
) -> bool:
    import numpy as np
    from faster_whisper.vad import get_speech_timestamps

    from vox2ai.audio_input import start_input_stream

    loop = asyncio.get_running_loop()
    frames: asyncio.Queue[tuple[float, NDArray[float32]]] = asyncio.Queue(maxsize=16)

    def enqueue(end: float, block: NDArray[float32]) -> None:
        if frames.full():
            frames.get_nowait()
        frames.put_nowait((end, block))

    def capture(indata: NDArray[float32], _count: int, timing: object, _status: object) -> None:
        # Translate the capture timestamp from PortAudio's stream clock to the loop clock.
        adc_time = getattr(timing, "inputBufferAdcTime", 0.0)
        end = loop.time()
        if adc_time:
            end += adc_time - getattr(timing, "currentTime", adc_time) + len(indata) / _SAMPLE_RATE
        loop.call_soon_threadsafe(enqueue, end, indata[:, 0].copy())

    async def listen(start: float) -> bool:
        pending = np.empty(0, dtype=np.float32)
        recent = np.zeros(6 * _BLOCK, dtype=np.float32)
        previous_end = start
        try:
            while True:
                end, chunk = await frames.get()
                if end <= start:
                    continue
                if abs(end - len(chunk) / _SAMPLE_RATE - previous_end) > 0.04:
                    pending = pending[:0]
                    recent.fill(0)
                previous_end = end
                pending = np.concatenate((pending, chunk))
                while len(pending) >= _BLOCK:
                    offset = round((end - len(pending) / _SAMPLE_RATE - start) * _SAMPLE_RATE)
                    block, pending = pending[:_BLOCK], pending[_BLOCK:]
                    recent[:-_BLOCK] = recent[_BLOCK:]
                    if _matches_echo(block, reference, offset):
                        recent[-_BLOCK:] = 0
                        continue
                    recent[-_BLOCK:] = block
                    if np.max(np.abs(block)) >= 0.008 and get_speech_timestamps(
                        recent, threshold=0.65, min_speech_duration_ms=160, speech_pad_ms=0
                    ):
                        if prefix is not None:
                            prefix.extend(recent.tobytes())
                            prefix.extend(pending.tobytes())
                        return True
        except Exception:
            _LOG.debug("Speech interruption monitor stopped", exc_info=True)
            return False

    stream = start_input_stream(
        sample_rate=_SAMPLE_RATE, channels=1, dtype="float32", callback=capture, device=device
    )
    start = loop.time()
    playback = asyncio.create_task(_run(player, str(output)))
    monitor = asyncio.create_task(listen(start))
    try:
        await asyncio.wait((playback, monitor), return_when=asyncio.FIRST_COMPLETED)
        if playback.done():
            await playback
            return False
        if monitor.result():
            return True
        await playback
        return False
    finally:
        with contextlib.suppress(Exception):
            stream.close()
        for task in (monitor, playback):
            if not task.done():
                task.cancel()
        cleanup = asyncio.gather(monitor, playback, return_exceptions=True)
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            await _settle(cleanup)
            raise


async def speak_interruptible(
    text: str, language: str, device: str, prefix: bytearray | None = None
) -> bool:
    """Speak locally and return true on detected speech after playback and capture stop.

    Pass the configured microphone ID or an empty string for the default. Serialize
    playback and open the recorder only after this coroutine returns. Manual cancellation
    still propagates and waits for cleanup. If automatic detection is unavailable, use
    ordinary cancellable playback and return false.
    """
    text = _speakable(text)
    if not text:
        return False
    try:
        with tempfile.TemporaryDirectory(prefix="vox2ai-speech-") as directory:
            output = Path(directory) / "speech.wav"
            player = await _render(text, language, output)
            reference = await asyncio.to_thread(_prepare_detector, output)
            return await _play_monitored(player, output, device, reference, prefix)
    except Exception:
        _LOG.debug("Interruptible speech unavailable; using ordinary playback", exc_info=True)
    await speak(text, language)
    return False
