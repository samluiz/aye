"""Native speech-to-speech sessions for the desktop backend."""

from __future__ import annotations

import asyncio
import base64
import json
import time
from collections.abc import Callable
from contextlib import ExitStack
from threading import Lock
from typing import Any

import numpy as np
import sounddevice as sd
from websockets.asyncio.client import ClientConnection, connect

from aye.audio_input import start_input_stream
from aye.i18n import T

EventCallback = Callable[[str, str], None]
Message = dict[str, Any]

_OUTPUT_RATE = 24_000
_BYTES_PER_SECOND = _OUTPUT_RATE * 2
_GEMINI_URL = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
)
_OPENAI_URL = "wss://api.openai.com/v1/realtime?model=gpt-realtime-2.1"

_GEMINI_SETUP = {
    "setup": {
        "model": "models/gemini-live-1",
        "generationConfig": {"responseModalities": ["AUDIO"]},
        "inputAudioTranscription": {},
        "outputAudioTranscription": {},
        "realtimeInputConfig": {"activityHandling": "START_OF_ACTIVITY_INTERRUPTS"},
    }
}

_PCM = {"type": "audio/pcm", "rate": _OUTPUT_RATE}
_OPENAI_SETUP = {
    "type": "session.update",
    "session": {
        "type": "realtime",
        "output_modalities": ["audio"],
        "audio": {
            "input": {
                "format": _PCM,
                "transcription": {"model": "gpt-4o-mini-transcribe"},
                "turn_detection": {
                    "type": "server_vad",
                    "create_response": True,
                    "interrupt_response": True,
                },
            },
            "output": {"format": _PCM, "voice": "marin"},
        },
    },
}


class _Playback:
    def __init__(self) -> None:
        self._lock = Lock()
        self._buffer = bytearray()
        self._submitted_bytes = 0
        self._playback_end = 0.0
        self.stream = sd.RawOutputStream(
            samplerate=_OUTPUT_RATE,
            channels=1,
            dtype="int16",
            blocksize=_OUTPUT_RATE // 50,
            latency="low",
            callback=self._fill,
        )

    def _fill(self, outdata: Any, _frames: int, timing: Any, _status: sd.CallbackFlags) -> None:
        with self._lock:
            size = min(len(outdata), len(self._buffer)) & ~1
            outdata[:] = self._buffer[:size] + bytes(len(outdata) - size)
            if size:
                del self._buffer[:size]
                self._submitted_bytes += size
                # Translate the PortAudio clock into the local monotonic clock.
                self._playback_end = (
                    time.monotonic()
                    + timing.outputBufferDacTime
                    - timing.currentTime
                    + size / _BYTES_PER_SECOND
                )

    def append(self, encoded: str) -> None:
        pcm = base64.b64decode(encoded)
        if len(pcm) % 2:
            raise RuntimeError(T("Live voice provider sent an incomplete PCM sample"))
        with self._lock:
            self._buffer.extend(pcm)

    def busy(self) -> bool:
        with self._lock:
            return bool(self._buffer) or self._playback_end > time.monotonic()

    def interrupt(self) -> int:
        """Drop pending samples and estimate how much of the current item played."""
        with self._lock:
            remaining = max(0.0, self._playback_end - time.monotonic())
            pending = bool(self._buffer) or remaining > 0
            played_ms = max(0, int((self._submitted_bytes / _BYTES_PER_SECOND - remaining) * 1000))
            self._buffer.clear()
            self._submitted_bytes = 0
            self._playback_end = 0.0
        if pending:
            # PortAudio may already hold samples beyond the callback's queue.
            self.stream.abort()
            self.stream.start()
        return played_ms

    def begin_item(self) -> None:
        with self._lock:
            self._submitted_bytes = 0


class _LiveEvents:
    def __init__(self, playback: _Playback, on_event: EventCallback) -> None:
        self.playback = playback
        self.on_event = on_event
        self._state = ""
        self._draining = False

    def state(self, value: str) -> None:
        self._draining = False
        if self._state != value:
            self._state = value
            self.on_event("state", value)

    def text(self, kind: str, value: str) -> None:
        if text := value.strip():
            self.on_event(kind, text)

    def audio(self, encoded: str) -> None:
        if encoded:
            self.playback.append(encoded)
            self.state("speaking")

    def complete(self) -> None:
        self._draining = True

    async def monitor_playback(self) -> None:
        while True:
            await asyncio.sleep(0.02)
            if self._draining and not self.playback.busy():
                self.state("listening")


def _decode(raw: str | bytes) -> Message:
    message: Message = json.loads(raw)
    if error := message.get("error"):
        detail = error.get("message", "Unknown error")
        raise RuntimeError(T("Live voice provider error: {error}", error=detail))
    return message


async def _receive_gemini(socket: ClientConnection, events: _LiveEvents) -> None:
    user_text: list[str] = []
    answer: list[str] = []
    interrupted = False
    async for raw in socket:
        message = _decode(raw)
        activity = message.get("voiceActivity", {}).get("type")
        if activity == "ACTIVITY_START":
            events.playback.interrupt()
            events.state("listening")
        elif activity == "ACTIVITY_END":
            events.state("thinking")

        content = message.get("serverContent", {})
        if transcript := content.get("inputTranscription"):
            user_text.append(transcript.get("text") or "")
            if transcript.get("finished", True):
                events.text("transcript", "".join(user_text))
                user_text.clear()
                if not events.playback.busy() and not interrupted:
                    events.state("thinking")

        if content.get("interrupted"):
            interrupted = True
            answer.clear()
            events.playback.interrupt()
            events.state("listening")

        if not interrupted:
            if text := content.get("outputTranscription", {}).get("text"):
                answer.append(text)
            for part in content.get("modelTurn", {}).get("parts", []):
                audio = part.get("inlineData", {})
                if audio.get("mimeType", "").startswith("audio/pcm"):
                    events.audio(audio.get("data", ""))

        if content.get("turnComplete"):
            if not interrupted:
                events.text("answer", "".join(answer))
                events.complete()
            answer.clear()
            interrupted = False


async def _receive_openai(socket: ClientConnection, events: _LiveEvents) -> None:
    response_id: str | None = None
    audio_item: tuple[str, int] | None = None
    answer = ""

    async for raw in socket:
        message = _decode(raw)
        kind = message["type"]
        if kind == "input_audio_buffer.speech_started":
            needs_truncation = response_id is not None or events.playback.busy()
            played_ms = events.playback.interrupt()
            events.state("listening")
            response_id = None
            answer = ""
            if audio_item is not None and needs_truncation:
                item_id, content_index = audio_item
                await socket.send(
                    json.dumps(
                        {
                            "type": "conversation.item.truncate",
                            "item_id": item_id,
                            "content_index": content_index,
                            "audio_end_ms": played_ms,
                        }
                    )
                )
            audio_item = None
        elif kind == "input_audio_buffer.speech_stopped":
            events.state("thinking")
        elif kind == "conversation.item.input_audio_transcription.completed":
            events.text("transcript", message["transcript"])
        elif kind == "response.created":
            response_id = message["response"]["id"]
            answer = ""
            events.state("thinking")
        elif kind == "response.output_audio.delta" and message["response_id"] == response_id:
            item = (message["item_id"], message["content_index"])
            if audio_item != item:
                events.playback.begin_item()
                audio_item = item
            events.audio(message["delta"])
        elif (
            kind == "response.output_audio_transcript.done"
            and message["response_id"] == response_id
        ):
            answer = message["transcript"]
        elif kind == "response.done" and message["response"]["id"] == response_id:
            response_id = None
            if message["response"]["status"] == "completed":
                events.text("answer", answer)
            else:
                events.playback.interrupt()
                audio_item = None
            events.complete()


async def _send_audio(
    socket: ClientConnection, microphone: asyncio.Queue[bytes], gemini: bool
) -> None:
    while True:
        data = base64.b64encode(await microphone.get()).decode("ascii")
        message: Message
        if gemini:
            message = {
                "realtimeInput": {"audio": {"data": data, "mimeType": "audio/pcm;rate=16000"}}
            }
        else:
            message = {"type": "input_audio_buffer.append", "audio": data}
        await socket.send(json.dumps(message))
        # send() can complete synchronously when the transport has capacity.
        await asyncio.sleep(0)


async def _stream(
    socket: ClientConnection, device: str, gemini: bool, on_event: EventCallback
) -> None:
    loop = asyncio.get_running_loop()
    microphone: asyncio.Queue[bytes] = asyncio.Queue(maxsize=12)

    def enqueue(data: bytes) -> None:
        if microphone.full():
            microphone.get_nowait()
        microphone.put_nowait(data)

    def capture(
        indata: np.ndarray, _frames: int, _timing: object, _status: sd.CallbackFlags
    ) -> None:
        loop.call_soon_threadsafe(enqueue, indata.tobytes())

    with ExitStack() as stack:
        playback = _Playback()
        stack.callback(playback.stream.close)
        playback.stream.start()
        stack.callback(playback.stream.abort)
        mic = start_input_stream(
            sample_rate=16_000 if gemini else _OUTPUT_RATE,
            channels=1,
            dtype="int16",
            device=device,
            callback=capture,
        )
        stack.callback(mic.close)
        stack.callback(mic.abort)
        events = _LiveEvents(playback, on_event)
        events.state("listening")
        receive = _receive_gemini if gemini else _receive_openai
        tasks = [
            asyncio.create_task(receive(socket, events)),
            asyncio.create_task(_send_audio(socket, microphone, gemini)),
            asyncio.create_task(events.monitor_playback()),
        ]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


async def run_live(provider: str, key: str, device: str, on_event: EventCallback) -> None:
    """Run a live session using a microphone ID or name and the default speaker.

    Call on_event on the event loop with state, transcript, and answer events.
    Cancelling the task aborts the audio streams and connection.
    """
    gemini = provider == "gemini_live"
    if gemini:
        url, headers = _GEMINI_URL, {"x-goog-api-key": key}
    elif provider == "openai_realtime":
        url, headers = _OPENAI_URL, {"Authorization": f"Bearer {key}"}
    else:
        raise ValueError(f"Unknown live voice provider: {provider}")

    async with connect(url, additional_headers=headers, close_timeout=1) as socket:
        try:
            async with asyncio.timeout(10):
                await socket.send(json.dumps(_GEMINI_SETUP if gemini else _OPENAI_SETUP))
                while True:
                    message = _decode(await socket.recv())
                    if (
                        "setupComplete" in message
                        if gemini
                        else message.get("type") == "session.updated"
                    ):
                        break
            await _stream(socket, device, gemini, on_event)
        except asyncio.CancelledError:
            socket.transport.abort()
            raise
