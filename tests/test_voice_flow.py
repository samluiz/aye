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
    monkeypatch.setattr(desktop_server, "last_speech_age", lambda age, _rate, **_options: age)
    monkeypatch.setattr(desktop_server, "load_model", Mock())
    monkeypatch.setattr(desktop_server, "transcribe_audio", transcribe)
    monkeypatch.setattr(desktop_server, "transcribe_samples", transcribe)
    monkeypatch.setattr(desktop_server, "_DRAFT_SECONDS", 0.02)
    monkeypatch.setattr(desktop_server, "_SPEECH_CHECK_SECONDS", 0.005)
    monkeypatch.setattr("vox2ai.speech.available", lambda: True)
    monkeypatch.setattr("vox2ai.speech.prepare", lambda *_args: None)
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
    result = stt.transcribe_audio(path, "small", previous_language="pt")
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


def test_low_rumble_is_removed_but_speech_frequencies_stay():
    time = np.arange(16000) / 16000
    rumble, tone = np.sin(2 * np.pi * 50 * time), np.sin(2 * np.pi * 400 * time)
    assert np.abs(stt._remove_rumble(rumble)).max() < 0.05
    assert np.abs(stt._remove_rumble(tone)).max() > 0.95
    assert stt._remove_rumble(np.empty(0, dtype=np.float32)).size == 0


@pytest.mark.parametrize(("text", "sent"), [("Abre o site.", True), ("Abre o.", False)])
async def test_a_finished_sentence_is_sent_sooner(voice, monkeypatch, text, sent):
    monkeypatch.setattr(desktop_server, "_SENTENCE_END_SECONDS", 0.05)
    voice.controller._config.voice.silence_timeout_ms = 5000
    voice.transcribe.return_value = stt.TranscriptionResult(text, "pt")
    await voice.controller.handle_command('{"type":"start_recording"}')
    voice.recorders[0].age = 0.0
    await asyncio.sleep(0.02)
    voice.recorders[0].age = None
    await asyncio.sleep(0.3)
    assert voice.controller._start_prompt_task.await_count == sent
    assert voice.transcribe.call_count == 1  # The draft is used, not repeated.
    await voice.controller.handle_command('{"type":"cancel"}')


async def test_speaking_again_replaces_the_draft(voice, monkeypatch):
    monkeypatch.setattr(desktop_server, "_SENTENCE_END_SECONDS", 0.4)
    voice.controller._config.voice.silence_timeout_ms = 5000
    voice.transcribe.side_effect = [
        stt.TranscriptionResult("Abre o site.", "pt"),
        stt.TranscriptionResult("Abre o site. E pesquisa bolo.", "pt"),
    ]
    await voice.controller.handle_command('{"type":"start_recording"}')
    voice.recorders[0].age = 0.0
    await asyncio.sleep(0.02)
    voice.recorders[0].age = None
    await asyncio.sleep(0.25)
    assert voice.transcribe.call_count == 1
    voice.recorders[0].age = 0.0  # The user was only pausing.
    await asyncio.sleep(0.05)
    voice.recorders[0].age = None
    await asyncio.wait_for(voice.controller._watch_task, 2)
    sent = voice.controller._start_prompt_task.await_args.args[0]
    assert sent == "Abre o site. E pesquisa bolo."


def test_parakeet_is_the_default_and_whisper_covers_other_languages(monkeypatch):
    engine = Mock()
    engine.recognize.return_value = " Que horas são? "
    monkeypatch.setattr(stt, "_load_parakeet", lambda: engine)
    speech_found = [{"start": 0, "end": 16000}]
    monkeypatch.setattr("faster_whisper.vad.get_speech_timestamps", lambda *_a, **_k: speech_found)
    samples = np.zeros(16000, dtype=np.float32)
    result = stt.transcribe_samples(samples, 16000)
    assert result == stt.TranscriptionResult("Que horas são?", "pt")
    speech_found.clear()
    with pytest.raises(NoSpeechError):
        stt.transcribe_samples(samples, 16000)
    assert stt._model_for("parakeet", "ja") == "small"
    assert stt._model_for("parakeet", "pt") == "parakeet"


@pytest.mark.parametrize(
    ("text", "previous", "language"),
    [
        ("Abre o YouTube e procura um vídeo.", None, "pt"),
        ("What is the weather today?", "pt", "en"),
        ("Firefox", "pt", "pt"),
        ("Firefox", None, None),
        ("Abre la carpeta y dime qué hay", None, "es"),
    ],
)
def test_guess_language(text, previous, language):
    assert stt.guess_language(text, previous) == language


@pytest.mark.parametrize("handsfree", [True, False])
async def test_reply_is_spoken_while_it_is_written(tmp_path, monkeypatch, handsfree):
    controller, _ = _make_controller(tmp_path)
    spoken = []

    async def play(clip, *_args):
        spoken.append(clip)

    monkeypatch.setattr(speech, "_synthesize", lambda text, *_args: (text, 1))
    monkeypatch.setattr(speech, "_play_clip", play)
    monkeypatch.setattr(desktop_server, "_ECHO_SECONDS", 0)
    monkeypatch.setattr(controller, "_handle_start_recording", AsyncMock())

    async def stream(_messages, _tools, on_delta):
        on_delta("O céu é azul por causa da luz, ")
        await asyncio.sleep(0.1)
        assert spoken == ["O céu é azul por causa da luz,"]
        assert controller.state == ServerState.SPEAKING
        on_delta("que se espalha no ar.")
        return SimpleNamespace(
            content="O céu é azul por causa da luz, que se espalha no ar.", tool_calls=[]
        )

    monkeypatch.setattr(controller._llm, "stream", stream)
    monkeypatch.setattr(speech, "available", lambda: True)
    controller._voice, controller._by_voice, controller._language = handsfree, True, "pt"
    await controller._start_prompt_task("Por que o céu é azul?", None)
    await asyncio.wait_for(controller._active_task, 2)
    assert spoken[1:] == ["que se espalha no ar."]
    if handsfree:
        controller._handle_start_recording.assert_awaited_once_with(resume=True)
    else:  # One spoken message gets one spoken reply, and the microphone stays closed.
        controller._handle_start_recording.assert_not_awaited()
        assert controller.state == ServerState.IDLE


async def test_typed_messages_are_not_spoken(tmp_path, monkeypatch):
    controller, _ = _make_controller(tmp_path)
    monkeypatch.setattr(speech, "Speaker", Mock(side_effect=AssertionError("spoke")))
    reply = SimpleNamespace(content="Oi.", tool_calls=[])
    monkeypatch.setattr(controller._llm, "stream", AsyncMock(return_value=reply))
    controller._by_voice = True  # The message before was spoken.
    await controller.handle_command('{"type":"submit_prompt","text":"oi"}')
    await asyncio.wait_for(controller._active_task, 2)
    assert controller.state == ServerState.IDLE


async def test_shortcut_interrupts_a_spoken_reply_and_listens(tmp_path, monkeypatch):
    controller, _ = _make_controller(tmp_path)
    controller._config.safety.command_approval = "auto"
    listen = AsyncMock()
    monkeypatch.setattr(controller, "_handle_start_recording", listen)
    controller._by_voice = controller._desktop = True
    controller._state = ServerState.SPEAKING
    await controller.handle_command('{"type":"interrupt"}')
    listen.assert_awaited_once()
    assert not controller.session().voice and controller.session().desktop


@pytest.mark.parametrize(
    ("text", "finished"),
    [
        ("Abre o navegador.", True),
        ("Que horas são?", True),
        ("No.", True),
        ("Procura um vídeo de.", False),
        ("Abre o navegador e...", False),
        ("Aumenta o", False),
        ("", False),
    ],
)
def test_sounds_finished(text, finished):
    assert stt.sounds_finished(text) is finished


async def test_voice_preview_plays_without_saving(tmp_path, monkeypatch):
    controller, events = _make_controller(tmp_path)
    controller._config.voice.language = "pt"
    speak = AsyncMock()
    monkeypatch.setattr(speech, "speak", speak)
    monkeypatch.setattr(speech, "prepare", Mock())
    await controller.handle_command('{"type":"preview_voice","voice":"m4"}')
    await controller._preview_task
    assert speak.await_args.args[1:] == ("pt", "m4")
    assert [e["playing"] for e in events if e["type"] == "voice_preview"] == [True, False]
    assert controller.config.voice.voice == ""
    controller._state = ServerState.LISTENING  # Never talk into an open microphone.
    await controller.handle_command('{"type":"preview_voice","voice":"m4"}')
    assert speak.await_count == 1
