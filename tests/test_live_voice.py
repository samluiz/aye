"""Mocked WebSocket and audio tests for native live voice."""

import asyncio
import json
import threading
from contextlib import asynccontextmanager
from types import SimpleNamespace

import numpy as np
import pytest

from vox2ai import live_voice

_PCM = b"\x01\x02\x03\x04"
_ENCODED = "AQIDBA=="


class _Socket:
    def __init__(self):
        self.sent = asyncio.Queue()
        self.incoming = asyncio.Queue()
        self.aborted = False
        self.closed = False
        self.transport = SimpleNamespace(abort=self.abort)

    def abort(self):
        self.aborted = True

    def push(self, message):
        # Gemini can deliver JSON in binary WebSocket frames.
        self.incoming.put_nowait(json.dumps(message).encode())

    async def send(self, raw):
        self.sent.put_nowait(json.loads(raw))

    async def recv(self):
        return await self.incoming.get()

    async def __aiter__(self):
        while (message := await self.recv()) is not None:
            yield message


class _Stream:
    def __init__(self, callback):
        self.callback = callback
        self.starts = 0
        self.aborts = 0
        self.closed = False

    def start(self):
        self.starts += 1

    def abort(self):
        self.aborts += 1

    def close(self):
        self.closed = True

    def render(self, size=4):
        buffer = bytearray(size)
        timing = SimpleNamespace(outputBufferDacTime=1.0, currentTime=1.0)
        self.callback(buffer, size // 2, timing, None)
        return buffer


@pytest.fixture
def session(monkeypatch):
    socket = _Socket()
    streams = {}

    @asynccontextmanager
    async def connect(url, *, additional_headers, close_timeout):
        socket.url = url
        socket.headers = additional_headers
        assert close_timeout <= 1
        try:
            yield socket
        finally:
            socket.closed = True

    def speaker(**kwargs):
        assert kwargs["samplerate"] == 24000
        assert kwargs["channels"] == 1
        assert kwargs["dtype"] == "int16"
        streams["speaker"] = _Stream(kwargs["callback"])
        return streams["speaker"]

    def microphone(**kwargs):
        assert kwargs["device"] == "7"
        assert kwargs["channels"] == 1
        assert kwargs["dtype"] == "int16"
        streams["input_rate"] = kwargs["sample_rate"]
        streams["mic"] = _Stream(kwargs["callback"])
        streams["mic"].start()
        return streams["mic"]

    monkeypatch.setattr(live_voice, "connect", connect)
    monkeypatch.setattr(live_voice.sd, "RawOutputStream", speaker)
    monkeypatch.setattr(live_voice, "start_input_stream", microphone)
    return socket, streams


async def _eventually(predicate):
    async with asyncio.timeout(1):
        while not predicate():
            await asyncio.sleep(0.001)


@pytest.mark.parametrize(
    ("provider", "ready", "rate"),
    [
        ("gemini_live", {"setupComplete": {}}, 16000),
        ("openai_realtime", {"type": "session.updated"}, 24000),
    ],
)
async def test_streams_microphone_after_setup_and_cancels(session, provider, ready, rate):
    socket, streams = session
    events = []
    loop_thread = threading.get_ident()

    def on_event(kind, value):
        assert threading.get_ident() == loop_thread
        events.append((kind, value))

    task = asyncio.create_task(live_voice.run_live(provider, "test-key", "7", on_event))
    setup = await asyncio.wait_for(socket.sent.get(), 1)
    assert not streams
    if provider == "gemini_live":
        assert socket.headers == {"x-goog-api-key": "test-key"}
        assert socket.url.endswith("GenerativeService.BidiGenerateContent")
        assert setup["setup"]["generationConfig"]["responseModalities"] == ["AUDIO"]
        assert "inputAudioTranscription" in setup["setup"]
        assert "outputAudioTranscription" in setup["setup"]
        assert "tools" not in setup["setup"]
        expected = {
            "realtimeInput": {"audio": {"mimeType": "audio/pcm;rate=16000", "data": _ENCODED}}
        }
    else:
        assert socket.headers == {"Authorization": "Bearer test-key"}
        assert "/v1/realtime?model=" in socket.url
        assert setup["type"] == "session.update"
        assert setup["session"]["audio"]["input"]["turn_detection"]["interrupt_response"]
        assert "tools" not in setup["session"]
        expected = {"type": "input_audio_buffer.append", "audio": _ENCODED}
        socket.push({"type": "session.created"})

    socket.push(ready)
    await _eventually(lambda: events == [("state", "listening")])
    assert streams["input_rate"] == rate
    await asyncio.to_thread(
        streams["mic"].callback, np.frombuffer(_PCM, dtype="<i2"), 2, None, None
    )
    assert await asyncio.wait_for(socket.sent.get(), 1) == expected
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 0.5)
    assert socket.aborted and socket.closed
    for name in ("mic", "speaker"):
        assert streams[name].closed
        assert streams[name].aborts == 1


async def test_gemini_transcripts_and_interruption(session):
    socket, streams = session
    events = []
    task = asyncio.create_task(
        live_voice.run_live("gemini_live", "key", "7", lambda *event: events.append(event))
    )
    socket.push({"setupComplete": {}})

    def content(**fields):
        socket.push({"serverContent": fields})

    def audio(text):
        content(
            outputTranscription={"text": text},
            modelTurn={
                "parts": [{"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": _ENCODED}}]
            },
        )

    content(interimInputTranscription={"text": "unpublished"})
    content(inputTranscription={"text": "First ", "finished": False})
    content(inputTranscription={"text": "question", "finished": True})
    audio("Interrupted")
    content(interrupted=True)
    content(turnComplete=True)
    await _eventually(lambda: streams.get("speaker") and streams["speaker"].aborts == 1)
    speaker = streams["speaker"]
    assert speaker.render() == bytes(4)

    content(inputTranscription={"text": "Second question"})
    audio("Hello")
    content(outputTranscription={"text": " there"}, turnComplete=True)
    await _eventually(lambda: ("answer", "Hello there") in events)
    assert events[-2:] == [("state", "speaking"), ("answer", "Hello there")]
    assert speaker.render(8) == _PCM + bytes(4)
    await _eventually(lambda: events[-1] == ("state", "listening"))
    assert [entry for entry in events if entry[0] != "state"] == [
        ("transcript", "First question"),
        ("transcript", "Second question"),
        ("answer", "Hello there"),
    ]
    socket.incoming.put_nowait(None)
    await asyncio.wait_for(task, 1)
    assert speaker.closed and socket.closed


async def test_openai_barge_in_truncates_and_ignores_cancelled_response(session):
    socket, streams = session
    events = []
    task = asyncio.create_task(
        live_voice.run_live("openai_realtime", "key", "7", lambda *event: events.append(event))
    )
    socket.push({"type": "session.updated"})
    await asyncio.wait_for(socket.sent.get(), 1)

    def send(kind, **fields):
        socket.push({"type": kind, **fields})

    def audio(response_id):
        send(
            "response.output_audio.delta",
            response_id=response_id,
            item_id=response_id,
            content_index=0,
            delta=_ENCODED,
        )

    send("input_audio_buffer.speech_stopped")
    send("conversation.item.input_audio_transcription.completed", transcript="First question")
    send("response.created", response={"id": "first"})
    audio("first")
    audio("first")
    await _eventually(lambda: ("state", "speaking") in events)
    speaker = streams["speaker"]
    assert speaker.render() == _PCM
    send("input_audio_buffer.speech_started")
    assert await asyncio.wait_for(socket.sent.get(), 1) == {
        "type": "conversation.item.truncate",
        "item_id": "first",
        "content_index": 0,
        "audio_end_ms": 0,
    }
    audio("first")
    send("response.output_audio_transcript.done", response_id="first", transcript="Interrupted")
    send("response.done", response={"id": "first", "status": "cancelled"})
    send("input_audio_buffer.speech_stopped")
    await _eventually(lambda: events[-1] == ("state", "thinking"))
    assert speaker.aborts == 1
    assert speaker.render() == bytes(4)

    send("response.created", response={"id": "second"})
    audio("second")
    send(
        "response.output_audio_transcript.done", response_id="second", transcript="Complete answer"
    )
    send("response.done", response={"id": "second", "status": "completed"})
    await _eventually(lambda: ("answer", "Complete answer") in events)
    assert speaker.render() == _PCM
    await _eventually(lambda: events[-1] == ("state", "listening"))
    assert [event for event in events if event[0] != "state"] == [
        ("transcript", "First question"),
        ("answer", "Complete answer"),
    ]
    socket.incoming.put_nowait(None)
    await asyncio.wait_for(task, 1)


async def test_provider_error_during_setup_never_starts_audio(session):
    socket, streams = session
    socket.push({"type": "error", "error": {"message": "Invalid setup"}})
    with pytest.raises(RuntimeError, match="Invalid setup"):
        await live_voice.run_live("openai_realtime", "key", "7", lambda *_: None)
    assert not streams and socket.closed
