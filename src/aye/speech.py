"""Local, cancellable speech output without startup-time model loading.

Speaks every language with a Supertonic voice chosen by the user. The model (about 400 MB)
is downloaded by install.sh, or the first time it is needed. espeak-ng is used only when
that model cannot be loaded.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import shutil
import tempfile
import threading
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from aye.errors import AudioError
from aye.i18n import T

if TYPE_CHECKING:
    from numpy import float32
    from numpy.typing import NDArray

_T = TypeVar("_T")
_LOG = logging.getLogger(__name__)
_THREADS = 2  # More threads spill onto slow cores and take twice as long on laptops.
_FIRST_CHUNK = 20
_MIN_CHUNK = 40
_MAX_CHUNK = 300
_LOCK = threading.Lock()


@dataclass(frozen=True)
class Voice:
    label: str
    style: str


# The first one is the default. The user picked these by ear in Brazilian Portuguese.
VOICES = {
    "f1": Voice(T("Female"), "F1"),
    "m4": Voice(T("Male 1"), "M4"),
    "m5": Voice(T("Male 2"), "M5"),
}


@lru_cache(maxsize=1)
def _load() -> Any:
    from supertonic import TTS

    return TTS(model="supertonic-3", intra_op_num_threads=_THREADS)


def prepare() -> None:
    """Download the voices if needed and load them. Blocking; later calls return at once."""
    with _LOCK:
        _load()


def _synthesize(text: str, language: str, voice: str = "") -> tuple[NDArray[float32], int]:
    from supertonic.config import AVAILABLE_LANGUAGES

    with _LOCK:
        engine = _load()
        _, unsupported = engine.model.text_processor.validate_text(text)
        for symbol in unsupported:
            text = text.replace(symbol, " ")
        code = _language_code(language)
        samples, _ = engine.synthesize(
            text,
            voice_style=engine.get_voice_style(VOICES.get(voice, VOICES["f1"]).style),
            lang=code if code in AVAILABLE_LANGUAGES else "na",
        )
        return _trim(samples.squeeze(), engine.sample_rate), engine.sample_rate


def _trim(samples: NDArray[float32], rate: int) -> NDArray[float32]:
    """Drop the half second of silence the model adds, keeping a natural short pause."""
    import numpy as np

    loud = np.flatnonzero(np.abs(samples) > 0.01)
    if not loud.size:
        return samples
    return samples[max(0, loud[0] - rate // 50) : loud[-1] + rate // 5]


def _player() -> str | None:
    return shutil.which("paplay") or shutil.which("aplay")


def available() -> bool:
    """Check for a way to play speech without loading models or opening audio devices."""
    return _player() is not None


def _voice(language: str) -> str:
    voice = language.strip().lower().replace("_", "-")
    if voice in ("", "auto") or not re.fullmatch(r"[a-z]{2,3}(?:-[a-z0-9]+)*", voice):
        return "en"
    return voice


def _language_code(language: str) -> str:
    return _voice(language).split("-")[0]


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
            raise AudioError(
                "Local speech command failed with exit code {code}.", code=process.returncode
            )
    except asyncio.CancelledError:
        # Cancellation can arrive while subprocess creation is still in flight.
        with contextlib.suppress(OSError):
            process = await _settle(spawning)
            await _settle(asyncio.create_task(_terminate(process)))
        raise
    except OSError as exc:
        raise AudioError("Could not run local speech output: {error}", error=exc) from exc
    finally:
        if process is not None and process.returncode is None:
            await _settle(asyncio.create_task(_terminate(process)))


def _number(raw: str) -> str:
    """Spell out a number written the Brazilian way, such as 1.299,90."""
    from num2words import num2words

    value = raw.replace(".", "") if re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d+)?", raw) else raw
    whole, _, decimals = value.replace(",", ".").partition(".")
    words = str(num2words(int(whole), lang="pt_BR"))
    if not decimals:
        return words
    zeros = "zero " * (len(decimals) - len(decimals.lstrip("0")))
    digits = str(num2words(int(decimals), lang="pt_BR")) if int(decimals) else ""
    return f"{words} vírgula {zeros}{digits}".rstrip()


def _reais(match: re.Match[str]) -> str:
    from num2words import num2words

    whole = int(match[1].replace(".", ""))
    cents = int((match[2] or "0").ljust(2, "0"))
    parts = []
    if whole or not cents:
        parts.append(f"{num2words(whole, lang='pt_BR')} {'real' if whole == 1 else 'reais'}")
    if cents:
        parts.append(f"{num2words(cents, lang='pt_BR')} {'centavo' if cents == 1 else 'centavos'}")
    return " e ".join(parts)


_PT_UNITS = {
    "%": "por cento",
    "°C": "graus",
    "°": "graus",
    "KB": "quilobytes",
    "MB": "megabytes",
    "GB": "gigabytes",
    "TB": "terabytes",
    "km": "quilômetros",
    "kg": "quilos",
}


def _spell_portuguese(text: str) -> str:
    """Write numbers as words, because the voice misreads many of them in Portuguese."""
    number = r"\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+(?:,\d+)?"
    text = re.sub(r"R\$\s*(\d{1,3}(?:\.\d{3})+|\d+)(?:,(\d{1,2}))?(?!\d)", _reais, text)
    text = re.sub(r"\b(\d{1,2})(?::|h)00\b", r"\1 horas", text)
    text = re.sub(r"\b(\d{1,2})(?::|h)(\d{2})\b", r"\1 e \2", text)
    text = re.sub(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", r"\1 do \2 de \3", text)
    text = re.sub(
        rf"({number})\s?({'|'.join(map(re.escape, _PT_UNITS))})(?!\w)",
        lambda match: f"{match[1]} {_PT_UNITS[match[2]]}",
        text,
    )
    # Leave names such as MP3 alone, and very long digit runs such as phone numbers.
    return re.sub(
        rf"(?<![\w,])(?:{number})(?!\w)",
        lambda match: _number(match[0]) if len(match[0]) <= 15 else " ".join(match[0]),
        text,
    )


def _speakable(text: str, language: str = "en") -> str:
    """Drop Markdown that a synthesizer would read out symbol by symbol."""
    text = re.sub(r"```.*?(```|\Z)", " ", text, flags=re.DOTALL)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"^\s*(#{1,6}|>|[-*+])\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"[*`|#~]+|(?<!\w)_+|_+(?!\w)", "", text)
    text = re.sub("[\U0001f000-\U0001faff\u2600-\u27bf\ufe0f\u200d]", "", text)
    if _language_code(language) == "pt":
        text = _spell_portuguese(text)
    return text.strip()


def _next_chunk(text: str, *, first: bool, final: bool) -> tuple[str, str]:
    """Split off the next part ready to be spoken. Return it with the remaining text."""
    text = re.sub(r"```.*?```", " ", text, flags=re.DOTALL).lstrip()
    speakable, fence, code = text.partition("```")
    # The first part may end at a comma, so that speech starts sooner.
    least, marks = (_FIRST_CHUNK, ".!?…:;,") if first else (_MIN_CHUNK, ".!?…:;")
    match = re.match(rf".{{{least},{_MAX_CHUNK}}}?(?:[{marks}](?=\s)|\n)", speakable, re.DOTALL)
    if match:
        end = match.end()
    elif len(speakable) > _MAX_CHUNK:
        end = speakable.rfind(" ", 1, _MAX_CHUNK)
        end = end if end > 0 else _MAX_CHUNK
    elif final or fence:
        end = len(speakable)
    else:
        return "", text
    rest = speakable[end:] + ("" if final else fence + code)
    return speakable[:end].strip(), rest


class Speaker:
    """Speak text while it is still being written, one sentence at a time.

    The microphone must stay closed until finish() returns. Laptop microphones hear the
    speakers loudly enough for the assistant to answer itself. Always await stop() at the
    end, which silences any remaining speech.
    """

    def __init__(self, language: str, voice: str = "") -> None:
        self._language = language
        self._voice = voice
        self._text = ""
        self._first = True
        self._waiting = 0
        self._quiet = asyncio.Event()
        self._quiet.set()
        self._chunks: asyncio.Queue[str | None] = asyncio.Queue()
        self._clips: asyncio.Queue[tuple[NDArray[float32], int] | str | None] = asyncio.Queue(1)
        self._task = asyncio.create_task(self._play())

    def feed(self, text: str, *, final: bool = False) -> None:
        self._text += text
        while True:
            chunk, rest = _next_chunk(self._text, first=self._first, final=final)
            if not chunk and (rest == self._text or not rest):
                self._text = rest
                return
            self._text = rest
            spoken = _speakable(chunk, self._language)
            if re.search(r"\w", spoken) and not self._task.done():
                self._first = False
                self._waiting += 1
                self._quiet.clear()
                self._chunks.put_nowait(spoken)

    async def drain(self) -> None:
        """Wait until everything said so far has been heard."""
        self.feed("", final=True)
        await self._quiet.wait()

    async def finish(self) -> None:
        """Speak the rest and wait. Raise AudioError if speech was not possible."""
        self.feed("", final=True)
        self._chunks.put_nowait(None)
        await self._task

    async def stop(self) -> None:
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)

    async def _prepare(self) -> None:
        # Runs ahead of playback, so the next sentence is ready when the current one ends.
        while (text := await self._chunks.get()) is not None:
            try:
                clip = await asyncio.to_thread(_synthesize, text, self._language, self._voice)
            except Exception:
                _LOG.warning("The natural voice failed; trying espeak-ng", exc_info=True)
                await self._clips.put(text)
            else:
                await self._clips.put(clip)
        await self._clips.put(None)

    async def _play(self) -> None:
        preparing = asyncio.create_task(self._prepare())
        try:
            with tempfile.TemporaryDirectory(prefix="aye-speech-") as directory:
                output = Path(directory) / "speech.wav"
                while (clip := await self._clips.get()) is not None:
                    if isinstance(clip, str):
                        await _speak_basic(clip, self._language)
                    else:
                        await _play_clip(*clip, output)
                    self._waiting -= 1
                    if not self._waiting:
                        self._quiet.set()
        finally:
            self._quiet.set()
            preparing.cancel()
            await asyncio.gather(preparing, return_exceptions=True)


async def _play_clip(samples: NDArray[float32], rate: int, output: Path) -> None:
    import soundfile as sf

    player = _player()
    if player is None:
        raise AudioError("Spoken replies need paplay or aplay.")
    sf.write(output, samples, rate)
    await _run(player, str(output))


async def speak(text: str, language: str, voice: str = "") -> None:
    """Speak a complete text. Cancel and await the task to stop output."""
    speaker = Speaker(language, voice)
    try:
        speaker.feed(text)
        await speaker.finish()
    finally:
        await speaker.stop()


async def _speak_basic(text: str, language: str) -> None:
    fallback = shutil.which("espeak-ng")
    if fallback is None:
        raise AudioError("Could not load the voice. Check the connection and try again.")
    await _run(fallback, "-v", _voice(language), "--stdin", text=text)
