from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

from vox2ai import speech
from vox2ai.errors import AudioError
from vox2ai.recorder import StreamingRecorder


@pytest.fixture(autouse=True)
def no_real_audio(monkeypatch):
    monkeypatch.delenv("VOX2AI_PIPER_MODEL", raising=False)
    monkeypatch.setattr(speech.shutil, "which", lambda _name: None)


async def test_unavailable_and_empty_text():
    assert not speech.available()
    await speech.speak("  ", "auto")
    with pytest.raises(AudioError, match="unavailable"):
        await speech.speak("Hello", "en")


@pytest.mark.parametrize("language,voice", [("pt_BR", "pt-br"), ("auto", "en"), ("-x", "en")])
async def test_espeak_uses_stdin(monkeypatch, language, voice):
    monkeypatch.setattr(
        speech.shutil, "which", lambda name: "/bin/espeak-ng" if name == "espeak-ng" else None
    )
    run = AsyncMock()
    monkeypatch.setattr(speech, "_run", run)
    assert speech.available()
    await speech.speak("--help; $(example)", language)
    run.assert_awaited_once_with(
        "/bin/espeak-ng", "-v", voice, "--stdin", text="--help; $(example)"
    )


def setup_piper(monkeypatch, tmp_path):
    model = tmp_path / "voice.onnx"
    model.touch()
    Path(str(model) + ".json").write_text("{}")
    monkeypatch.setenv("VOX2AI_PIPER_MODEL", str(model))
    monkeypatch.setattr(speech.shutil, "which", lambda name: "/bin/" + name)
    return model


async def test_piper_and_temporary_cleanup(monkeypatch, tmp_path):
    model = setup_piper(monkeypatch, tmp_path)
    run = AsyncMock()
    monkeypatch.setattr(speech, "_run", run)
    assert speech.available()
    await speech.speak("Hello", "en")
    synthesis, playback = run.await_args_list
    assert synthesis.args[:3] == ("/bin/piper", "--model", str(model))
    assert synthesis.kwargs == {"text": "Hello"}
    output = Path(synthesis.args[-1])
    assert playback.args == ("/bin/paplay", str(output))
    assert not output.parent.exists()


async def test_piper_failure_falls_back(monkeypatch, tmp_path):
    setup_piper(monkeypatch, tmp_path)
    run = AsyncMock(side_effect=[AudioError("bad voice"), None])
    monkeypatch.setattr(speech, "_run", run)
    await speech.speak("Hello", "en")
    assert run.await_args_list[-1].args[0] == "/bin/espeak-ng"


async def test_piper_cancel_never_falls_back(monkeypatch, tmp_path):
    setup_piper(monkeypatch, tmp_path)
    run = AsyncMock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr(speech, "_run", run)
    with pytest.raises(asyncio.CancelledError):
        await speech.speak("Hello", "en")
    assert run.await_count == 1
    assert not Path(run.await_args.args[-1]).parent.exists()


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
    task = asyncio.create_task(speech._run(sys.executable, "-c", "import time; time.sleep(60)"))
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
        await speech._run(sys.executable, "-c", "raise SystemExit(7)")


async def test_missing_executable():
    with pytest.raises(AudioError, match="Could not run"):
        await speech._run("/nonexistent/vox2ai-speech-test")


async def test_import_does_not_load_whisper_or_audio():
    await speech._run(
        sys.executable,
        "-c",
        "import sys; import vox2ai.speech; import vox2ai.stt; "
        "assert 'faster_whisper' not in sys.modules; "
        "assert 'sounddevice' not in sys.modules",
    )


def test_echo_matching_allows_buffering_delay_and_attenuation():
    rng = np.random.default_rng(42)
    reference = rng.normal(0, 0.1, 48000).astype(np.float32)
    echo = reference[8001:9025] * 0.17
    voice = rng.normal(0, 0.03, len(echo)).astype(np.float32)
    assert speech._matches_echo(echo, reference, 13600)
    assert not speech._matches_echo(voice, reference, 13600)
    assert not speech._matches_echo(echo + voice, reference, 13600)


@pytest.mark.parametrize("scenario", ["echo", "headphones", "overlap", "noise", "manual"])
async def test_interruptible_playback(monkeypatch, scenario):
    from faster_whisper import vad

    from vox2ai import audio_input

    rng = np.random.default_rng(42)
    reference = rng.normal(0, 0.1, 48000).astype(np.float32)
    stream = Mock()
    started = asyncio.Event()
    player_stopped = asyncio.Event()
    callbacks = []

    def render(output):
        output.touch()
        return reference

    def open_stream(**kwargs):
        assert kwargs["device"] == "3"
        callbacks.append(kwargs["callback"])
        return stream

    def vad_result(recent, **_options):
        # Synthetic signal stands in for the speech decision from the bundled VAD.
        has_signal = np.count_nonzero(np.abs(recent) > 0.008) >= 3 * speech._BLOCK
        return [{"start": 0, "end": len(recent)}] if has_signal and scenario != "noise" else []

    finish = asyncio.Event()

    async def run(*args, **_kwargs):
        if args[0] == "espeak-ng":
            return
        started.set()
        try:
            await finish.wait()
        finally:
            player_stopped.set()

    monkeypatch.setattr(audio_input, "start_input_stream", open_stream)
    monkeypatch.setattr(vad, "get_speech_timestamps", vad_result)
    monkeypatch.setattr(speech.shutil, "which", lambda name: name)
    monkeypatch.setattr(speech, "_prepare_detector", render)
    monkeypatch.setattr(speech, "_run", run)
    prefix = bytearray()
    task = asyncio.create_task(speech.speak_interruptible("hello", "en", "3", prefix))
    await asyncio.wait_for(started.wait(), 2)

    if scenario == "manual":
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        for i in range(6):
            offset = speech._BLOCK * i
            echo = reference[offset : offset + speech._BLOCK] * 0.12
            unrelated = rng.normal(0, 0.04, len(echo)).astype(np.float32)
            chunk = {"echo": echo, "overlap": echo + unrelated}.get(scenario, unrelated)
            callbacks[0](chunk[:, None], len(chunk), SimpleNamespace(), None)
            await asyncio.sleep(0.064)
        expected = scenario in {"headphones", "overlap"}
        if not expected:
            assert not task.done()
            finish.set()
        assert await asyncio.wait_for(task, 2) is expected
        assert bool(prefix) is expected

    assert player_stopped.is_set()
    stream.close.assert_called_once_with()


async def test_interruptible_falls_back_when_capture_unavailable(monkeypatch):
    render = AsyncMock(return_value="player")
    play = AsyncMock(side_effect=AudioError("no microphone"))
    ordinary = AsyncMock()
    monkeypatch.setattr(speech, "_render", render)
    monkeypatch.setattr(speech, "_prepare_detector", Mock(return_value=np.zeros(1)))
    monkeypatch.setattr(speech, "_play_monitored", play)
    monkeypatch.setattr(speech, "speak", ordinary)

    assert not await speech.speak_interruptible("hello", "en", "unavailable")
    ordinary.assert_awaited_once_with("hello", "en")
    assert not await speech.speak_interruptible("  ", "en", "unavailable")
    assert render.await_count == 1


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
