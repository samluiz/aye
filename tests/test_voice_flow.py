import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest
import pytest_asyncio
import soundfile as sf
from test_desktop_server import _make_controller, wait_state

from vox2ai import desktop_server, speech, stt
from vox2ai.desktop_server import ServerState
from vox2ai.errors import NoSpeechError
from vox2ai.recorder import RecordedAudio, StreamingRecorder


@pytest_asyncio.fixture
async def voice(tmp_path, monkeypatch):
    controller, events = _make_controller(tmp_path)
    recorders = []

    class Recorder:
        def __init__(self, **_kwargs):
            self.age = None
            recorders.append(self)

        start = cancel = Mock()

        def recent(self, _seconds):
            return self.age

        def stop(self):
            return RecordedAudio(Path(tmp_path / "voice.wav"), 1.0, 0.1)

    transcribe = Mock(return_value=stt.TranscriptionResult("oi", "pt"))
    monkeypatch.setattr(desktop_server, "StreamingRecorder", Recorder)
    monkeypatch.setattr(desktop_server, "last_speech_age", lambda age, _rate: age)
    monkeypatch.setattr(desktop_server, "load_model", Mock())
    monkeypatch.setattr(desktop_server, "transcribe_audio", transcribe)
    monkeypatch.setattr(desktop_server, "_SPEECH_CHECK_SECONDS", 0.005)
    monkeypatch.setattr("vox2ai.speech.available", lambda: True)
    monkeypatch.setattr(controller, "_start_prompt_task", AsyncMock())
    controller._config.voice.silence_timeout_ms = 60
    return SimpleNamespace(
        controller=controller, events=events, recorders=recorders, transcribe=transcribe
    )


@pytest.mark.parametrize("command", ["start_recording", "start_conversation"])
async def test_auto_send_off_waits_for_the_user(voice, command):
    voice.controller._config.voice.auto_finish = False
    await voice.controller.handle_command(f'{{"type":"{command}"}}')
    voice.recorders[0].age = 0.0
    await asyncio.sleep(0.03)
    voice.recorders[0].age = None
    await asyncio.sleep(0.15)
    assert voice.controller.state == ServerState.LISTENING
    voice.transcribe.assert_not_called()
    await voice.controller.handle_command('{"type":"stop_recording"}')
    await wait_state(voice.controller, ServerState.TRANSCRIBING)


async def test_auto_send_waits_for_speech_then_silence(voice):
    voice.controller._config.voice.auto_finish = True
    await voice.controller.handle_command('{"type":"start_recording"}')
    await asyncio.sleep(0.12)  # Silence before speaking never sends.
    assert voice.controller.state == ServerState.LISTENING
    voice.recorders[0].age = 0.0
    await asyncio.sleep(0.12)  # Still talking.
    assert voice.controller.state == ServerState.LISTENING
    voice.recorders[0].age = None
    await asyncio.wait_for(voice.controller._watch_task, 1)
    voice.controller._start_prompt_task.assert_awaited_once()


async def test_handsfree_survives_noise_without_an_error(voice):
    voice.transcribe.side_effect = NoSpeechError("nothing")
    await voice.controller.handle_command('{"type":"start_conversation"}')
    await voice.controller._finish_recording(voice.controller._generation)
    assert voice.controller.state == ServerState.LISTENING
    assert voice.controller.session().voice
    assert len(voice.recorders) == 2
    assert not [e for e in voice.events if e["type"] == "error"]


def test_uncertain_language_falls_back_to_the_previous_one(tmp_path, monkeypatch):
    path = tmp_path / "voice.wav"
    sf.write(path, np.zeros(16000, dtype="float32"), 16000)
    model = Mock()
    guess = SimpleNamespace(language="en", language_probability=0.48)
    model.transcribe.side_effect = [([], guess), ([SimpleNamespace(text="oi")], guess)]
    monkeypatch.setattr(stt, "_load_model", lambda _name: model)
    result = stt.transcribe_audio(path, previous_language="pt")
    assert result == stt.TranscriptionResult("oi", "pt")
    assert model.transcribe.call_args.kwargs["language"] == "pt"


def test_recent_returns_only_the_latest_samples():
    recorder = StreamingRecorder(sample_rate=10)
    recorder._frames = [np.full((8, 1), value, dtype="float32") for value in (1, 2)]
    assert recorder.recent(1.0).tolist() == [1, 1, *[2] * 8]


def test_markdown_is_not_read_aloud():
    text = "## Oi\n- **Abra** o `site` [aqui](https://x.io/a)\n```sh\nls\n```\nsnake_case fica"
    assert speech._speakable(text).split() == [
        "Oi",
        "Abra",
        "o",
        "site",
        "aqui",
        "snake_case",
        "fica",
    ]
