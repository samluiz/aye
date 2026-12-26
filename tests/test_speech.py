from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest

from vox2ai import speech
from vox2ai.errors import AudioError
from vox2ai.recorder import StreamingRecorder

_real_run = speech._run
_real_synthesize = speech._synthesize


@pytest.fixture(autouse=True)
def played(monkeypatch):
    """Replace synthesis and playback. Return the order in which things happened."""
    events = []

    def synthesize(text, language, _voice):
        events.append(("synthesize", text, language))
        return np.zeros(100, dtype=np.float32), 44100

    async def run(*args, text=None):
        assert text is not None or Path(args[-1]).is_file()
        events.append(("run", args, text))

    monkeypatch.setattr(speech, "_synthesize", synthesize)
    monkeypatch.setattr(speech, "_run", run)
    monkeypatch.setattr(speech.shutil, "which", lambda name: "/bin/" + name)
    return events


async def test_unavailable_and_empty_text(monkeypatch, played):
    monkeypatch.setattr(speech.shutil, "which", lambda _name: None)
    assert not speech.available()
    await speech.speak("  ", "auto")
    await speech.speak("```sh\nls\n```", "pt")
    with pytest.raises(AudioError, match="paplay"):
        await speech.speak("Hello", "en")
    assert not [event for event in played if event[0] == "run"]


async def test_sentences_play_in_order_and_files_are_removed(played):
    first = "A primeira frase é longa o bastante para tocar sozinha."
    await speech.speak(f"{first} Esta é a segunda.", "pt")
    spoken = [event for event in played if event[0] == "synthesize"]
    assert [event[1:] for event in spoken] == [(first, "pt"), ("Esta é a segunda.", "pt")]
    playback = [event[1] for event in played if event[0] == "run"]
    assert [args[0] for args in playback] == ["/bin/paplay"] * 2
    assert not Path(playback[0][-1]).parent.exists()


def split(text, *, final=True):
    parts, first = [], True
    while text:
        part, text = speech._next_chunk(text, first=first, final=final)
        if not part:
            break
        parts.append(part)
        first = False
    return parts, text


def test_text_is_split_where_a_pause_is_natural():
    assert split("Claro! Já abri.") == (["Claro! Já abri."], "")
    sky = "O céu é azul porque a luz do Sol, ao passar pelo ar, se espalha em todas as direções. Só"
    first, second = "O céu é azul porque a luz do Sol,", sky[34:-3]
    assert split(sky, final=False) == ([first, second], "Só")
    assert split("O preço é R$ 1", final=False) == ([], "O preço é R$ 1")
    long = "palavra " * 100 + "x" * 700
    parts, _ = split(long, final=False)
    assert max(map(len, parts)) <= speech._MAX_CHUNK


def test_code_blocks_are_never_spoken():
    text = "Use este comando no terminal:\n```sh\nls. la\n"
    parts, rest = split(text, final=False)
    assert parts == ["Use este comando no terminal:"]
    assert split(rest + "```\nPronto.", final=True)[0] == ["Pronto."]
    assert split(rest, final=True)[0] == []


async def test_drain_waits_for_speech_and_allows_more(played):
    speaker = speech.Speaker("pt")
    speaker.feed("Vou enviar o e-mail")
    await asyncio.wait_for(speaker.drain(), 2)
    assert [event[0] for event in played] == ["synthesize", "run"]
    speaker.feed("Enviado.")
    await asyncio.wait_for(speaker.finish(), 2)
    await speaker.stop()
    assert [event[0] for event in played] == ["synthesize", "run"] * 2


def test_silence_around_speech_is_trimmed():
    samples = np.concatenate([np.zeros(5000), np.ones(1000), np.zeros(6000)]).astype(np.float32)
    assert len(speech._trim(samples, 10000)) == 200 + 1000 + 2000 - 1
    assert len(speech._trim(np.zeros(10, dtype=np.float32), 10000)) == 10


async def test_espeak_is_only_a_fallback(monkeypatch, played):
    monkeypatch.setattr(speech, "_synthesize", Mock(side_effect=RuntimeError("no model")))
    await speech.speak("--help; $(example)", "pt_BR")
    assert played == [("run", ("/bin/espeak-ng", "-v", "pt-br", "--stdin"), "--help; $(example)")]
    monkeypatch.setattr(speech.shutil, "which", lambda name: None if "espeak" in name else name)
    with pytest.raises(AudioError, match="Could not load the voice"):
        await speech.speak("Hello", "en")


async def test_cancel_stops_playback(monkeypatch):
    started, stopped = asyncio.Event(), asyncio.Event()

    async def run(*_args, **_kwargs):
        started.set()
        try:
            await asyncio.Future()
        finally:
            stopped.set()

    monkeypatch.setattr(speech, "_run", run)
    task = asyncio.create_task(speech.speak("Hello", "en"))
    await asyncio.wait_for(started.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stopped.is_set()


@pytest.mark.parametrize(
    ("text", "spoken"),
    [
        ("custa R$ 899,90", "custa oitocentos e noventa e nove reais e noventa centavos"),
        ("custa R$ 1.299", "custa mil, duzentos e noventa e nove reais"),
        ("R$ 0,50 ou R$ 1", "cinquenta centavos ou um real"),
        ("em 45% e 128 GB", "em quarenta e cinco por cento e cento e vinte e oito gigabytes"),
        ("às 15:30, 28°C", "às quinze e trinta, vinte e oito graus"),
        ("às 9h00.", "às nove horas."),
        ("2,05 km", "dois vírgula zero cinco quilômetros"),
        ("ação ✅ MP3 no Fedora", "ação  MP3 no Fedora"),
    ],
)
def test_portuguese_numbers_are_spelled_out(text, spoken):
    assert speech._speakable(text, "pt") == spoken
    assert any(char.isdigit() for char in speech._speakable(text, "en"))


@pytest.mark.parametrize("during_spawn", [False, True])
async def test_cancel_reaps_process(monkeypatch, during_spawn):
    original = asyncio.create_subprocess_exec
    spawned = asyncio.Event()
    release = asyncio.Event()
    processes = []

    async def create(*args, **kwargs):
        process = await original(*args, **kwargs)
        processes.append(process)
        spawned.set()
        if during_spawn:
            await release.wait()
        return process

    monkeypatch.setattr(speech.asyncio, "create_subprocess_exec", create)
    task = asyncio.create_task(_real_run(sys.executable, "-c", "import time; time.sleep(60)"))
    await asyncio.wait_for(spawned.wait(), 3)
    task.cancel()
    await asyncio.sleep(0)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 3)
    assert processes[0].returncode is not None


async def test_command_failure():
    with pytest.raises(AudioError, match="exit code 7"):
        await _real_run(sys.executable, "-c", "raise SystemExit(7)")


async def test_missing_executable():
    with pytest.raises(AudioError, match="Could not run"):
        await _real_run("/nonexistent/vox2ai-speech-test")


async def test_import_does_not_load_whisper_or_audio():
    await _real_run(
        sys.executable,
        "-c",
        "import sys; import vox2ai.speech; import vox2ai.stt; "
        "assert 'faster_whisper' not in sys.modules; "
        "assert 'sounddevice' not in sys.modules",
    )


async def test_terminate_escalates_to_kill():
    class StubbornProcess:
        returncode = None
        terminated = False
        killed = False

        def terminate(self):
            self.terminated = True

        def kill(self):
            self.killed = True
            self.returncode = -9

        async def wait(self):
            if self.returncode is None:
                await asyncio.Event().wait()
            return self.returncode

    process = StubbornProcess()
    await speech._terminate(process)
    assert process.terminated and process.killed


def test_recorder_levels_follow_sample_count():
    levels = []
    recorder = StreamingRecorder(sample_rate=16000, on_audio_level=levels.append)
    for _ in range(10):
        recorder._callback(np.full((640, 1), 0.1, dtype=np.float32), 640, None, None)
    assert len(levels) == 10
    assert levels[0].rms == pytest.approx(0.1)
    recorder.cancel()
    assert recorder._level_samples == 0


@pytest.mark.parametrize(("voice", "style"), [("", "F1"), ("m5", "M5"), ("removed", "F1")])
def test_selected_voice_is_used(monkeypatch, voice, style):
    engine = Mock(sample_rate=10)
    engine.model.text_processor.validate_text.return_value = (True, [])
    engine.synthesize.return_value = (np.ones((1, 10), dtype=np.float32), None)
    monkeypatch.setattr(speech, "_load", lambda: engine)
    _real_synthesize("Oi", "pt_BR", voice)
    engine.get_voice_style.assert_called_once_with(style)
    assert engine.synthesize.call_args.kwargs["lang"] == "pt"
