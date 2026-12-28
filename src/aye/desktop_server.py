"""Local WebSocket backend controller for Aye."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
import os
import secrets
import tempfile
import time
import uuid
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path
from typing import Any

import websockets
from platformdirs import user_runtime_path

from aye import accessibility, live_voice, speech, voice_approval
from aye.agent import AgentLoop, ApprovalRequest, build_default_registry
from aye.audio_input import list_input_devices
from aye.audio_test import AudioInputTestSession
from aye.commands import classify_command_risk, is_blocked, run_command
from aye.config import AppConfig, LLMConfig, load_config, save_config
from aye.conversation import ConversationMemory
from aye.desktop_control import DESKTOP_TOOL_NAMES, WAIT_TOOL, DesktopControl
from aye.desktop_protocol import (
    AnswerApprovalCommand,
    AnswerDeltaEvent,
    AnswerDoneEvent,
    AnswerStartEvent,
    ApproveToolCommand,
    AudioLevelEvent,
    AudioTestLevelEvent,
    BackendEvent,
    CancelCommand,
    CaptureScreenCommand,
    ClearConversationCommand,
    ConversationClearedEvent,
    DenyToolCommand,
    ErrorEvent,
    GetSettingsCommand,
    InterruptCommand,
    ListModelsCommand,
    ModelsEvent,
    PauseCommand,
    PreviewVoiceCommand,
    ProviderTestResultEvent,
    ResumeCommand,
    RunCommandDirectCommand,
    ScreenReadyEvent,
    SessionEvent,
    SetDesktopCommand,
    SetInterfaceLanguageCommand,
    SettingsEvent,
    StartAudioTestCommand,
    StartConversationCommand,
    StartRecordingCommand,
    StateEvent,
    StopAudioTestCommand,
    StopRecordingCommand,
    SubmitPromptCommand,
    TestProviderCommand,
    ToolApprovalRequiredEvent,
    ToolFinishedEvent,
    ToolStartedEvent,
    TranscriptEvent,
    UpdateSettingsCommand,
    VoicePreviewEvent,
    WindowsReplyCommand,
    WindowsRequestEvent,
    parse_client_command,
    serialize_event,
)
from aye.errors import AyeError, LLMError, NoSpeechError
from aye.i18n import T, interface_language, set_language, shown, system_language
from aye.llm import LLMClient
from aye.models import list_models
from aye.providers import (
    SUBSCRIPTIONS,
    TEXT_ONLY,
    get_template,
    live_key,
    probe_ollama_model,
    secret_id,
    test_provider_connection,
)
from aye.recorder import AudioLevel, StreamingRecorder
from aye.reminders import Reminders
from aye.screen_context import (
    CapturedScreen,
    capture_screen,
    ocr_available,
    ocr_screen,
    screen_capture_available,
)
from aye.secrets import get_secret_store
from aye.settings import needs_setup, sanitize_config
from aye.stt import (
    TranscriptionResult,
    last_speech_age,
    load_model,
    sounds_finished,
    transcribe_audio,
    transcribe_samples,
)
from aye.subscriptions import discard_claude

log = logging.getLogger("aye")

_SPEECH_CHECK_SECONDS = 0.1
_CONTEXT_SECONDS = 2.0  # Less context makes the detector miss words in a noisy room.
_DRAFT_SECONDS = 0.35  # Transcribe during the pause, not after it.
_SENTENCE_END_SECONDS = 0.8  # A finished sentence is sent sooner than the full timeout.
_NO_SPEECH_SECONDS = 60
_WINDOWS_SECONDS = 3
_REPLY_SECONDS = 8
_PREVIEW = T(
    "Hi! I am your assistant. Tomorrow will be sunny, with a high of twenty-eight degrees."
)
# Shown while the user must act: False for a yes or no, True when they do a step themselves.
_ANSWER_HINT = {
    False: T("Press Ctrl+Space to answer by voice."),
    True: T("Press Ctrl+Space when you are done."),
}
_ECHO_SECONDS = 0.3  # Let the end of our own speech fade before listening.


class ServerState(StrEnum):
    IDLE = "idle"
    SPEAKING = "speaking"
    LISTENING = "listening"
    TRANSCRIBING = "transcribing"
    THINKING = "thinking"
    ANSWERING = "answering"
    APPROVAL_REQUIRED = "approval_required"
    ERROR = "error"


class DesktopController:
    """Single-flow controller connecting voice, screen, and the unified PC agent."""

    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self._state = ServerState.IDLE
        self._conversation = ConversationMemory(max_turns=10)
        self._llm = LLMClient(config.llm)
        self.reminders = Reminders()
        self._tools = build_default_registry(config.safety, self.reminders)
        self._pause_requested = False
        self._resumed: asyncio.Event | None = None  # Set only while a step is held.
        self._window_replies: dict[int, asyncio.Future[str]] = {}
        self._window_request = 0

        self._broadcast: Callable[[BackendEvent], None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

        self._live = False
        self._voice = False
        self._language = config.voice.language
        self._spoken_language: str | None = None
        self._desktop = False
        self._generation = 0
        self._active_task: asyncio.Task[None] | None = None
        self._active_agent: AgentLoop | None = None
        self._approval_future: asyncio.Future[bool] | None = None
        self._approval_request: ApprovalRequest | None = None
        self._asking: asyncio.Task[None] | None = None
        self._question: asyncio.Task[None] | None = None
        self._by_voice = False
        self._voice_task: asyncio.Task[None] | None = None
        self._desktop_allowed: int | None = None

        self._recorder: StreamingRecorder | None = None
        self._last_speech_at = 0.0
        self._draft: asyncio.Task[TranscriptionResult] | None = None
        self._draft_at = 0.0
        self._speaker: speech.Speaker | None = None
        self._preview_task: asyncio.Task[None] | None = None
        self._prewarm_task: asyncio.Task[None] | None = None
        self._speech_detected = False
        self._speaking = False
        self._watch_task: asyncio.Task[None] | None = None
        self._preload_task: asyncio.Task[Any] | None = None

        self._audio_test: AudioInputTestSession | None = None
        self._models_task: asyncio.Task[None] | None = None
        self._screens: dict[str, CapturedScreen] = {}

    @property
    def state(self) -> ServerState:
        return self._state

    @property
    def config(self) -> AppConfig:
        return self._config

    def set_broadcast(
        self,
        fn: Callable[[BackendEvent], None],
        loop: asyncio.AbstractEventLoop,
    ) -> None:
        self._broadcast = fn
        self._loop = loop

    def _show_error(self, message: str) -> None:
        log.warning("Shown to user: %s", message)
        self._send(ErrorEvent(message=message))

    def _send(self, event: BackendEvent) -> None:
        if self._broadcast is not None:
            self._broadcast(event)

    def _send_threadsafe(self, event: BackendEvent) -> None:
        if self._loop is not None and self._broadcast is not None:
            self._loop.call_soon_threadsafe(self._broadcast, event)

    def _set_state(self, state: ServerState, message: str = "") -> None:
        if state == ServerState.IDLE:
            self._pause_requested = False
            if self._voice:
                self._voice = False
                self._send(self.session())
        self._state = state
        self._send(StateEvent(state=state.value, message=message))

    def session(self) -> SessionEvent:
        return SessionEvent(
            voice=self._voice, desktop=self._desktop, paused=self._resumed is not None
        )

    def _settings_event(self) -> SettingsEvent:
        try:
            devices = list_input_devices()
        except Exception:
            devices = []
        return SettingsEvent(
            config=sanitize_config(self._config),
            audio_devices=devices,
            voices=[
                {"id": key, "label": shown(voice.label)} for key, voice in speech.VOICES.items()
            ],
            capabilities={
                "voice": bool(devices),
                "tts": self._config.voice.mode != "local" or speech.available(),
                "screen": screen_capture_available(),
                "ocr": ocr_available(),
            },
        )

    def _rebuild_clients(self) -> None:
        self._llm = LLMClient(self._config.llm)
        self._tools = build_default_registry(self._config.safety, self.reminders)

    # ── Command dispatch ──────────────────────────────────────

    async def handle_command(self, raw: str) -> None:
        cmd = parse_client_command(raw)
        if cmd is None:
            self._show_error(T("Invalid command payload."))
            return

        if isinstance(cmd, StartConversationCommand):
            if self._state != ServerState.IDLE:
                return
            if self._config.voice.mode != "local":
                await self._stop_preview()
                self._start_live()
                return
            if not speech.available():
                self._show_error(T("Spoken replies need paplay or aplay."))
                return
            self._voice = True
            self._send(self.session())
            self._prepare_voice()
            await self._handle_start_recording()
        elif isinstance(cmd, InterruptCommand):
            if self._live:
                await self._handle_cancel()
                self._start_live()
            elif self._by_voice and self._state == ServerState.SPEAKING:
                voice = self._voice
                desktop = self._desktop and self._config.safety.command_approval == "auto"
                await self._handle_cancel()
                self._voice, self._desktop = voice, desktop
                self._send(self.session())
                await self._handle_start_recording()
            elif self._state == ServerState.APPROVAL_REQUIRED:
                self._answer_now()
        elif isinstance(cmd, SetDesktopCommand):
            if not cmd.enabled and self._desktop:
                await self._handle_cancel()
            elif self._state == ServerState.IDLE and cmd.enabled:
                if self._config.llm.provider in TEXT_ONLY:
                    name = get_template(self._config.llm.provider).display_name
                    self._show_error(
                        T(
                            "{provider} works for text chat only. "
                            "Choose another provider in Settings for desktop control.",
                            provider=name,
                        )
                    )
                elif not self._config.llm.supports_vision:
                    self._show_error(
                        T("Desktop control needs supports_vision = true in config.toml.")
                    )
                else:
                    self._desktop = True
            self._send(self.session())
        elif isinstance(cmd, PauseCommand):
            self._pause_requested = self._desktop and self._active_agent is not None
        elif isinstance(cmd, ResumeCommand):
            if self._resumed is not None:
                self._resumed.set()
        elif isinstance(cmd, WindowsReplyCommand):
            reply = self._window_replies.get(cmd.id)
            if reply is not None and not reply.done():
                reply.set_result(cmd.result)
        elif isinstance(cmd, SubmitPromptCommand):
            await self._handle_submit_prompt(cmd.text, cmd.screen_context_id)
        elif isinstance(cmd, StartRecordingCommand):
            await self._handle_start_recording()
        elif isinstance(cmd, StopRecordingCommand):
            await self._handle_stop_recording()
        elif isinstance(cmd, CancelCommand):
            await self._handle_cancel()
        elif isinstance(cmd, ClearConversationCommand):
            await self._handle_cancel()
            self._conversation.clear()
            self._clear_screens()
            self._send(ConversationClearedEvent())
        elif isinstance(cmd, ApproveToolCommand):
            self._resolve_approval(True, for_task=cmd.for_task)
        elif isinstance(cmd, DenyToolCommand):
            self._resolve_approval(False)
        elif isinstance(cmd, AnswerApprovalCommand):
            self._answer_in_writing(cmd.text)
        elif isinstance(cmd, SetInterfaceLanguageCommand):
            set_language(cmd.language)
        elif isinstance(cmd, RunCommandDirectCommand):
            await self._handle_run_command_direct(cmd.command)
        elif isinstance(cmd, CaptureScreenCommand):
            await self._handle_capture_screen()
        elif isinstance(cmd, GetSettingsCommand):
            self._send(self._settings_event())
        elif isinstance(cmd, UpdateSettingsCommand):
            self._handle_update_settings(cmd.patch)
        elif isinstance(cmd, TestProviderCommand):
            await self._handle_test_provider(cmd.llm)
        elif isinstance(cmd, ListModelsCommand):
            # Listing can take seconds. A newer selection replaces the pending request.
            if self._models_task is not None:
                self._models_task.cancel()
            self._models_task = asyncio.create_task(self._handle_list_models(cmd.llm))
        elif isinstance(cmd, StartAudioTestCommand):
            self._handle_start_audio_test(cmd.device)
        elif isinstance(cmd, StopAudioTestCommand):
            self._stop_audio_test()
        elif isinstance(cmd, PreviewVoiceCommand):
            await self._handle_preview_voice(cmd.voice)

    # ── Voice recording ───────────────────────────────────────

    def _start_live(self) -> None:
        mode = self._config.voice.mode
        key = live_key(mode, self._config.llm)
        if not key:
            var = "GEMINI_API_KEY" if mode == "gemini_live" else "OPENAI_API_KEY"
            self._show_error(
                T("Set {variable} in the backend environment for live voice.", variable=var)
            )
            return
        self._stop_audio_test()
        self._generation += 1
        self._live = self._voice = True
        self._desktop = False
        self._send(self.session())
        self._set_state(ServerState.THINKING, T("Connecting to live voice…"))
        self._active_task = asyncio.create_task(self._run_live(mode, key, self._generation))

    async def _run_live(self, mode: str, key: str, generation: int) -> None:
        def event(kind: str, text: str) -> None:
            if generation != self._generation:
                return
            if kind == "state":
                self._set_state(ServerState(text))
            elif kind == "transcript":
                self._send(TranscriptEvent(text=text))
                self._conversation.append("user", text)
            elif kind == "answer":
                self._send(AnswerStartEvent())
                self._send(AnswerDoneEvent(text=text))
                self._conversation.append("assistant", text)

        try:
            await live_voice.run_live(mode, key, self._config.voice.input_device, event)
        except Exception as exc:
            if generation == self._generation:
                self._show_error(
                    T("Live voice failed. {error}", error=shown(exc).replace(key, "[hidden]")[:240])
                )
        finally:
            if generation == self._generation:
                self._active_task = None
                self._live = False
                self._set_state(ServerState.IDLE)

    async def _handle_start_recording(self, *, resume: bool = False) -> None:
        if not resume and self._state in (
            ServerState.SPEAKING,
            ServerState.LISTENING,
            ServerState.TRANSCRIBING,
            ServerState.THINKING,
            ServerState.ANSWERING,
            ServerState.APPROVAL_REQUIRED,
        ):
            return

        self._stop_audio_test()
        await self._stop_preview()
        self._generation += 1
        generation = self._generation
        self._last_speech_at = time.monotonic()
        self._speech_detected = False
        self._speaking = False
        self._draft = None
        self._by_voice = True  # Decides how the agent is prepared below.

        recorder = StreamingRecorder(
            sample_rate=self._config.voice.sample_rate,
            min_duration_seconds=self._config.voice.min_duration_seconds,
            min_rms=self._config.voice.min_rms,
            input_device=self._config.voice.input_device,
            on_audio_level=lambda lvl: self._on_audio_level(lvl, generation),
        )
        try:
            recorder.start()
        except AyeError as exc:
            self._show_error(str(exc))
            self._set_state(ServerState.IDLE)
            return

        self._recorder = recorder
        self._set_state(ServerState.LISTENING, T("Listening..."))
        self._watch_task = asyncio.create_task(self._watch_speech(recorder, generation))
        # Load the model while the user talks, not after.
        self._preload_task = asyncio.create_task(self._preload_model())
        if self._prewarm_task is None or self._prewarm_task.done():
            self._prewarm_task = asyncio.create_task(self._prewarm_agent(generation))

    async def _prewarm_agent(self, generation: int) -> None:
        with contextlib.suppress(Exception):  # The request itself reports the real error.
            await self._build_agent(generation).prewarm()
        if self._state == ServerState.IDLE:  # Cancelled meanwhile.
            await discard_claude()

    def _prepare_voice(self) -> None:
        """Load the voice in the background, so the reply starts sooner."""
        if self._voice_task is None or self._voice_task.done():
            self._voice_task = asyncio.create_task(self._load_voice())

    async def _load_voice(self) -> None:
        try:
            await asyncio.to_thread(speech.prepare)
        except Exception:
            log.warning("Could not load the voice", exc_info=True)

    async def _preload_model(self) -> None:
        with contextlib.suppress(Exception):  # Transcription reports the real error.
            voice = self._config.voice
            await asyncio.to_thread(load_model, voice.whisper_model, voice.language)

    def _on_audio_level(self, level: AudioLevel, generation: int) -> None:
        if generation != self._generation or self._state != ServerState.LISTENING:
            return
        self._send_threadsafe(
            AudioLevelEvent(rms=level.rms, peak=level.peak, speaking=self._speaking)
        )

    async def _watch_speech(self, recorder: StreamingRecorder, generation: int) -> None:
        """Send after the user stops talking, judged by speech rather than loudness."""
        voice = self._config.voice
        while generation == self._generation and self._recorder is recorder:
            await asyncio.sleep(_SPEECH_CHECK_SECONDS)
            try:
                samples = recorder.recent(_CONTEXT_SECONDS)
                age = await asyncio.to_thread(
                    last_speech_age, samples, voice.sample_rate, talking=self._speech_detected
                )
            except Exception:
                log.exception("Speech detection stopped. Recording must be sent manually.")
                return
            if generation != self._generation or self._recorder is not recorder:
                return
            now = time.monotonic()
            self._speaking = age is not None and age < 0.3
            if age is not None:
                self._speech_detected = True
                self._last_speech_at = max(self._last_speech_at, now - age)
            # Read live, so changing the setting takes effect immediately.
            if not self._config.voice.auto_finish:
                continue
            silence = now - self._last_speech_at
            limit = self._config.voice.silence_timeout_ms / 1000
            draft = self._current_draft()
            if self._speech_detected and silence >= _DRAFT_SECONDS and draft is None:
                if self._draft is None or self._draft.done():
                    self._start_draft(recorder)
            elif draft is not None and draft.done():
                if isinstance(draft.exception(), NoSpeechError):
                    self._speech_detected = False  # It was only noise. Keep listening.
                    self._last_speech_at = now
                    continue
                if not draft.exception() and sounds_finished(draft.result().raw_text):
                    limit = min(limit, _SENTENCE_END_SECONDS)
            if self._speech_detected and silence >= limit:
                await self._finish_recording(generation, automatic=True)
                return
            if not self._speech_detected and silence >= _NO_SPEECH_SECONDS:
                await self._handle_cancel()
                return

    def _start_draft(self, recorder: StreamingRecorder) -> None:
        """Transcribe what was said so far, in case the user has finished."""
        voice = self._config.voice
        self._draft_at = self._last_speech_at
        self._draft = asyncio.create_task(
            asyncio.to_thread(
                transcribe_samples,
                recorder.recent(3600),
                voice.sample_rate,
                voice.whisper_model,
                voice.language,
                self._spoken_language,
            )
        )
        # A draft can be abandoned. The final transcription reports real errors.
        self._draft.add_done_callback(lambda task: task.cancelled() or task.exception())

    def _current_draft(self) -> asyncio.Task[TranscriptionResult] | None:
        """Return the draft unless the user spoke again after it was started."""
        return self._draft if self._last_speech_at - self._draft_at < 0.2 else None

    async def _handle_stop_recording(self) -> None:
        if self._state != ServerState.LISTENING:
            return
        asyncio.create_task(self._finish_recording(self._generation))

    async def _finish_recording(self, generation: int, *, automatic: bool = False) -> None:
        if generation != self._generation or self._recorder is None:
            return
        recorder = self._recorder
        self._recorder = None
        self._set_state(ServerState.TRANSCRIBING, T("Transcribing..."))

        recorded = None
        draft = self._current_draft() if automatic else None
        try:
            if draft is not None:
                await asyncio.to_thread(recorder.cancel)
                result = await draft
            else:
                recorded = await asyncio.to_thread(recorder.stop)
                if generation != self._generation:
                    return
                result = await asyncio.to_thread(
                    transcribe_audio,
                    recorded.path,
                    self._config.voice.whisper_model,
                    self._config.voice.language,
                    self._spoken_language,
                )
        except Exception as exc:
            if generation == self._generation:
                if self._voice and isinstance(exc, NoSpeechError):
                    # A cough or noise should not end a handsfree conversation.
                    await self._handle_start_recording(resume=True)
                    return
                self._show_error(str(exc))
                self._set_state(ServerState.IDLE)
            return
        finally:
            if recorded is not None:
                with contextlib.suppress(OSError):
                    recorded.path.unlink()

        if generation != self._generation:
            return

        self._language = (
            (result.language or "en")
            if self._config.voice.language == "auto"
            else self._config.voice.language
        )
        self._spoken_language = result.language
        text = result.raw_text.strip()
        self._send(TranscriptEvent(text=text))
        self._prepare_voice()
        await self._start_prompt_task(text, screen_context_id=None)

    # ── Unified Prompt & Agent Execution ──────────────────────

    async def _handle_submit_prompt(
        self,
        text: str,
        screen_context_id: str | None = None,
    ) -> None:
        cleaned = text.strip()
        if not cleaned:
            self._show_error(T("Empty prompt."))
            return
        if self._state != ServerState.IDLE:
            self._show_error(T("Busy — wait or cancel the current request."))
            return
        self._by_voice = False
        await self._start_prompt_task(cleaned, screen_context_id=screen_context_id)

    async def _start_prompt_task(
        self,
        prompt: str,
        screen_context_id: str | None,
    ) -> None:
        if self._config.llm.provider != "codex" and needs_setup(self._config):
            self._show_error(T("Configure an AI provider or start local Ollama first."))
            self._send(self._settings_event())
            self._set_state(ServerState.IDLE)
            return

        self._generation += 1
        generation = self._generation
        self._answer_started = False
        self._suppress_delta = False
        self._said = ""
        self._set_state(ServerState.THINKING, T("Thinking..."))
        self._active_task = asyncio.create_task(
            self._run_prompt(prompt, screen_context_id, generation)
        )

    async def _run_prompt(
        self,
        prompt: str,
        screen_context_id: str | None,
        generation: int,
    ) -> None:
        screen = self._screens.pop(screen_context_id, None) if screen_context_id else None
        try:
            history = self._conversation.as_chat_messages()
            if screen is not None:
                answer = await self._answer_with_screen(prompt, screen, history, generation)
            else:
                if self._by_voice and speech.available():
                    self._speaker = speech.Speaker(self._language, self._config.voice.voice)
                answer = await self._run_agent(prompt, history, generation)
            answer = shown(answer, self._language if self._speaker else None)

            if generation != self._generation:
                return

            self._conversation.append("user", prompt)
            self._conversation.append("assistant", answer)
            if not self._answer_started:
                self._delta(answer, generation)
            self._send(AnswerDoneEvent(text=answer))
            self._active_agent = None
            if self._speaker is not None:
                self._set_state(ServerState.SPEAKING, T("Speaking…"))
                if self._suppress_delta and answer.startswith(self._said):
                    self._speaker.feed(answer.removeprefix(self._said))
                # The microphone stays closed, or the assistant would hear and answer itself.
                await self._speaker.finish()
                await asyncio.sleep(_ECHO_SECONDS)
                if generation == self._generation:
                    self._active_task = None
                    if self._voice:
                        await self._handle_start_recording(resume=True)
                    else:
                        self._set_state(ServerState.IDLE)
            else:
                self._set_state(ServerState.IDLE)
        except asyncio.CancelledError:
            return
        except AyeError as exc:
            if generation == self._generation:
                self._show_error(str(exc))
                self._set_state(ServerState.IDLE)
        except Exception as exc:
            log.exception("Unexpected agent error")
            if generation == self._generation:
                self._show_error(T("Internal error: {error}", error=exc))
                self._set_state(ServerState.IDLE)
        finally:
            speaker, self._speaker = self._speaker, None
            if speaker is not None:
                await speaker.stop()
            if screen is not None:
                with contextlib.suppress(OSError):
                    screen.image_path.unlink()
            if generation == self._generation:
                self._active_agent = None
                self._active_task = None

    async def _run_agent(
        self,
        prompt: str,
        history: list[dict[str, str]],
        generation: int,
        image: str | None = None,
        screen_context: bool = False,
    ) -> str:
        agent = self._build_agent(generation, screen_context)
        self._active_agent = agent
        try:
            return await agent.run(prompt, history=history, image=image)
        finally:
            if agent.desktop:
                await agent.desktop.close()
                # Automatic mode keeps the switch on, so each request does not need a click.
                automatic = self._config.safety.command_approval == "auto"
                self._desktop = self._desktop and automatic
                self._send(self.session())

    def _on_tool_start(self, tool: str, summary: str) -> None:
        if self._speaker is not None:
            self._speaker.feed("", final=True)  # Say what was announced while the tool runs.
        self._send(ToolStartedEvent(tool=tool, summary=summary))

    def _build_agent(self, generation: int, screen_context: bool = False) -> AgentLoop:
        automatic = self._config.safety.command_approval == "auto"
        desktop = (
            DesktopControl(remember=automatic, ask_extension=self._ask_extension)
            if self._desktop
            else None
        )
        return AgentLoop(
            desktop=desktop,
            screen_context=screen_context,
            spoken=self._by_voice,
            on_delta=lambda delta: self._delta(delta, generation),
            llm_client=self._llm,
            tool_registry=self._tools,
            safety=self._config.safety,
            on_tool_start=self._on_tool_start,
            on_tool_finish=lambda tool, ok, summary, out: self._send(
                ToolFinishedEvent(tool=tool, success=ok, summary=summary, output=out)
            ),
            request_approval=lambda req: self._await_user_approval(req, generation),
            wait_if_paused=self._hold_while_paused,
            manage_windows=self._manage_windows,
        )

    async def _hold_while_paused(self) -> bool:
        """Hold the next desktop step if the user is using the mouse."""
        if not self._pause_requested:
            return False
        self._pause_requested = False
        self._resumed = asyncio.Event()
        self._send(self.session())
        try:
            await self._resumed.wait()
        finally:
            self._resumed = None
            self._send(self.session())
        return True

    async def _manage_windows(self, args: dict[str, Any]) -> str:
        window = args.get("id")
        reply = await self._ask_extension(
            str(args.get("action", "")),
            window=window if isinstance(window, int) else None,
            text=str(args.get("text", "")),
        )
        return reply[:8000]

    async def _ask_extension(
        self, action: str, *, window: int | None = None, text: str = ""
    ) -> str:
        self._window_request += 1
        number = self._window_request
        reply: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self._window_replies[number] = reply
        self._send(WindowsRequestEvent(id=number, action=action, window=window, text=text))
        try:
            return await asyncio.wait_for(reply, _WINDOWS_SECONDS)
        except TimeoutError:
            return "Error: the GNOME extension did not answer, so this is unavailable now."
        finally:
            del self._window_replies[number]

    async def _answer_with_screen(
        self,
        question: str,
        screen: CapturedScreen,
        history: list[dict[str, str]],
        generation: int,
    ) -> str:
        if self._config.llm.supports_vision and self._config.llm.provider not in TEXT_ONLY:
            raw = await asyncio.to_thread(screen.image_path.read_bytes)
            image = f"data:{screen.mime_type};base64," + base64.b64encode(raw).decode()
            return await self._run_agent(question, history, generation, image)
        if not ocr_available():
            raise AyeError("Enable vision or install Tesseract to read screenshots.")
        ocr_text = await asyncio.to_thread(
            ocr_screen, screen.image_path, self._config.voice.language
        )
        if isinstance(ocr_text, AyeError):
            raise ocr_text
        combined = f"Screen OCR text:\n{ocr_text}\n\nQuestion: {question}"
        return await self._run_agent(combined, history, generation, screen_context=True)

    async def _await_user_approval(
        self,
        req: ApprovalRequest,
        generation: int,
    ) -> bool:
        if generation != self._generation:
            return False
        desktop = req.tool in DESKTOP_TOOL_NAMES
        if desktop and self._desktop_allowed == generation:
            return True

        loop = asyncio.get_running_loop()
        future: asyncio.Future[bool] = loop.create_future()
        self._approval_future = future
        self._approval_request = req

        self._set_state(ServerState.APPROVAL_REQUIRED, _ANSWER_HINT[req.tool == WAIT_TOOL])
        self._send(
            ToolApprovalRequiredEvent(
                tool=req.tool,
                summary=req.summary,
                command=req.command,
                risk=req.risk,
                detail=req.detail,
                blocked=False,
                task_scope=desktop,
            )
        )
        if self._by_voice:
            self._asking = asyncio.create_task(self._ask_by_voice(req, generation, future))
        try:
            approved = await future
        finally:
            asking, self._asking = self._asking, None
            if asking is not None:
                asking.cancel()
                await asyncio.gather(asking, return_exceptions=True)
            if self._approval_future is future:
                self._approval_future = self._approval_request = None

        if generation == self._generation:
            self._set_state(ServerState.THINKING, T("Running...") if approved else T("Thinking..."))
        return approved

    def _answer_in_writing(self, text: str) -> None:
        """Take a typed yes or no, as strictly as a spoken one."""
        req, future = self._approval_request, self._approval_future
        if req is None or future is None or future.done() or req.tool == WAIT_TOOL:
            return
        answer = voice_approval.parse_reply(text)
        if answer is not None:
            self._resolve_approval(answer)
            return
        hint = T("That was not a clear yes or no. Nothing was done yet.")
        self._set_state(ServerState.APPROVAL_REQUIRED, hint)

    @property
    def _question_language(self) -> str:
        """Speak as the user did, or as the interface does when they have only typed."""
        return interface_language() if self._language in ("", "auto") else self._language

    def _answer_now(self) -> None:
        """Handle the shortcut while something waits for the user."""
        req, future = self._approval_request, self._approval_future
        if req is None or future is None or future.done():
            return
        if req.tool == WAIT_TOOL:
            self._resolve_approval(True)
        elif self._question is not None:
            self._question.cancel()  # Stop talking and listen.
        elif self._asking is None or self._asking.done():
            self._asking = asyncio.create_task(
                self._ask_by_voice(req, self._generation, future, silent=True)
            )

    async def _say(self, text: str) -> None:
        """Speak after what was already being said. The shortcut skips both."""

        async def play() -> None:
            if self._speaker is not None:
                await self._speaker.drain()  # Never talk over ourselves or into the reply.
            await speech.speak(text, self._question_language, self._config.voice.voice)

        question = self._question = asyncio.create_task(play())
        try:
            await asyncio.wait({question})
            if not question.cancelled():
                question.result()
            elif self._speaker is not None:
                skipped = self._speaker
                self._speaker = speech.Speaker(self._language, self._config.voice.voice)
                await skipped.stop()
        finally:
            self._question = None
            question.cancel()
            await asyncio.gather(question, return_exceptions=True)

    async def _ask_by_voice(
        self,
        req: ApprovalRequest,
        generation: int,
        future: asyncio.Future[bool],
        *,
        silent: bool = False,
    ) -> None:
        """Ask aloud and accept a clear yes or no. The buttons keep working meanwhile."""
        try:
            if req.tool == WAIT_TOOL:
                await self._say(shown(req.spoken, self._question_language))
                return
            language = self._question_language
            spoken = shown(req.spoken, language)
            action = voice_approval.describe(req.tool, spoken, req.command, language)
            described = req.tool == "run_command" and req.spoken
            warning = voice_approval.caution(req.warning, language) if described else ""
            for attempt in range(2):
                if attempt or not silent:
                    # The microphone opens after playback, so the question cannot answer itself.
                    await self._say(
                        voice_approval.question(
                            action, language, warning=warning, retry=attempt > 0
                        )
                    )
                await asyncio.sleep(_ECHO_SECONDS)
                self._set_state(ServerState.APPROVAL_REQUIRED, T("Listening. Say yes or no."))
                try:
                    reply = await self._listen_for_reply()
                finally:
                    if not future.done():
                        self._set_state(ServerState.APPROVAL_REQUIRED, _ANSWER_HINT[False])
                answer = voice_approval.parse_reply(reply)
                log.info("Spoken approval for %s: %s", req.tool, answer)
                if generation != self._generation or future.done():
                    return
                if answer is not None:
                    self._resolve_approval(answer)
                    return
        except Exception:
            # The buttons still work, so a voice problem must not end the request.
            log.exception("Could not ask by voice")

    async def _listen_for_reply(self) -> str:
        """Record one short answer. Return an empty string when nothing is said."""
        voice = self._config.voice
        recorder = StreamingRecorder(
            sample_rate=voice.sample_rate,
            min_duration_seconds=0.3,
            min_rms=0.0,
            input_device=voice.input_device,
        )
        recorder.start()
        try:
            heard = False
            deadline = time.monotonic() + _REPLY_SECONDS
            while time.monotonic() < deadline:
                await asyncio.sleep(_SPEECH_CHECK_SECONDS)
                age = await asyncio.to_thread(
                    last_speech_age,
                    recorder.recent(_CONTEXT_SECONDS),
                    voice.sample_rate,
                    talking=heard,
                )
                heard = heard or age is not None
                if heard and (age is None or age > 0.7):
                    break
            if not heard:
                return ""
            recorded = await asyncio.to_thread(recorder.stop)
        finally:
            recorder.cancel()
        try:
            result = await asyncio.to_thread(
                transcribe_audio, recorded.path, voice.whisper_model, self._language
            )
            return result.raw_text
        except NoSpeechError:
            return ""
        finally:
            recorded.path.unlink(missing_ok=True)

    def _resolve_approval(self, approved: bool, *, for_task: bool = False) -> None:
        if self._approval_future is not None and not self._approval_future.done():
            if (
                approved
                and for_task
                and self._approval_request is not None
                and self._approval_request.tool in DESKTOP_TOOL_NAMES
            ):
                # Bound to this request's generation, so it ends with the request.
                self._desktop_allowed = self._generation
            self._approval_future.set_result(approved)

    async def _handle_run_command_direct(self, command: str) -> None:
        """Run a shell command clicked from a Markdown code card, using the same approval gate."""
        if self._state != ServerState.IDLE:
            return
        cmd = command.strip()
        if not cmd:
            return
        if is_blocked(cmd, self._config.safety):
            self._send(
                ToolApprovalRequiredEvent(
                    tool="run_command",
                    summary=cmd,
                    command=cmd,
                    risk="high",
                    detail=T("Blocked by safety policy."),
                    blocked=True,
                )
            )
            return

        self._by_voice = False
        self._generation += 1
        generation = self._generation
        self._set_state(ServerState.THINKING)
        self._active_task = asyncio.create_task(self._run_direct_command_task(cmd, generation))

    async def _run_direct_command_task(self, cmd: str, generation: int) -> None:
        try:
            req = ApprovalRequest(
                tool="run_command",
                summary=cmd,
                command=cmd,
                risk=classify_command_risk(cmd),
                detail=T("Working directory: {path}", path=self._config.safety.working_directory),
            )
            approved = await self._await_user_approval(req, generation)
            if not approved or generation != self._generation:
                if generation == self._generation:
                    self._set_state(ServerState.IDLE)
                return

            self._send(ToolStartedEvent(tool="run_command", summary=cmd))
            cwd = Path(self._config.safety.working_directory).expanduser()
            if not cwd.exists():
                cwd = Path.home()
            result = await asyncio.to_thread(
                run_command,
                cmd,
                cwd,
                self._config.safety.timeout_seconds,
                self._config.safety.max_output_chars,
            )
            out = (
                result.stdout.strip()
                or result.stderr.strip()
                or shown(T("Exited {code}", code=result.exit_code))
            )
            self._send(
                ToolFinishedEvent(
                    tool="run_command",
                    success=result.exit_code == 0 and not result.timed_out,
                    summary=cmd,
                    output=out[:2000],
                )
            )
            self._set_state(ServerState.IDLE)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            if generation == self._generation:
                self._show_error(str(exc))
                self._set_state(ServerState.IDLE)
        finally:
            if generation == self._generation:
                self._active_task = None

    def _delta(self, delta: str, generation: int) -> None:
        if not delta or generation != self._generation or self._suppress_delta:
            return
        if not self._answer_started:
            self._answer_started = True
            self._set_state(ServerState.SPEAKING if self._speaker else ServerState.ANSWERING)
            self._send(AnswerStartEvent())
        elif self._speaker and self._state == ServerState.THINKING:
            self._set_state(ServerState.SPEAKING)  # Talking again after an approval.
        # Delay potentially private XML regions until the final sanitized answer.
        if "<" in delta:
            self._suppress_delta = True
            delta = delta.split("<", 1)[0]
        if delta:
            self._send(AnswerDeltaEvent(delta=delta))
            self._said += delta
            if self._speaker is not None:
                self._speaker.feed(delta)

    # ── Cancellation ──────────────────────────────────────────

    async def _handle_cancel(self) -> None:
        await self._stop_preview()
        self._generation += 1
        self._clear_screens()
        self._live = self._desktop = self._voice = False
        self._send(self.session())
        if self._recorder is not None:
            self._recorder.cancel()
            self._recorder = None
        if self._active_agent is not None:
            self._active_agent.cancel()
            self._active_agent = None
        if self._approval_future is not None and not self._approval_future.done():
            self._approval_future.set_result(False)
            self._approval_future = None
        if self._active_task is not None and not self._active_task.done():
            self._active_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._active_task
            self._active_task = None
        await discard_claude()
        self._set_state(ServerState.IDLE)

    # ── Screen capture ────────────────────────────────────────

    async def _handle_capture_screen(self) -> None:
        generation = self._generation
        result = await capture_screen()
        if isinstance(result, AyeError):
            self._show_error(str(result))
            return
        if generation != self._generation:
            result.image_path.unlink(missing_ok=True)
            return
        self._clear_screens()
        context_id = uuid.uuid4().hex[:12]
        self._screens[context_id] = result
        self._send(
            ScreenReadyEvent(
                context_id=context_id,
                image_path=str(result.image_path),
                width=result.width,
                height=result.height,
            )
        )

    def _clear_screens(self) -> None:
        for captured in self._screens.values():
            with contextlib.suppress(OSError):
                captured.image_path.unlink()
        self._screens.clear()

    # ── Settings & Audio Test ─────────────────────────────────

    def _handle_update_settings(self, patch: dict[str, Any]) -> None:
        try:
            updated = apply_settings_patch(self._config, patch)
            if updated.llm.provider == "ollama" and not updated.llm.model:
                updated.llm.model = probe_ollama_model() or ""
            save_config(updated)
        except Exception as exc:
            self._show_error(T("Invalid settings: {error}", error=exc))
            return

        # Keep the previous endpoint's key too, so switching back does not lose it.
        if updated.llm.api_key != self._config.llm.api_key:
            for llm in (self._config.llm, updated.llm):
                if llm.api_key:
                    with contextlib.suppress(Exception):
                        get_secret_store().save(secret_id(llm), llm.api_key)
        self._config = updated
        self._rebuild_clients()
        self._send(self._settings_event())

    async def _handle_test_provider(self, llm_override: dict[str, Any] | None) -> None:
        try:
            test_cfg = apply_settings_patch(self._config, {"llm": llm_override or {}}).llm
        except ValueError:
            self._send(ProviderTestResultEvent(ok=False, message=T("Invalid provider settings.")))
            return
        ok, message = await asyncio.to_thread(test_provider_connection, test_cfg)
        self._send(ProviderTestResultEvent(ok=ok, message=message))

    async def _handle_list_models(self, llm_override: dict[str, Any]) -> None:
        provider = str(llm_override.get("provider") or self._config.llm.provider)
        try:
            config = apply_settings_patch(self._config, {"llm": llm_override}).llm
            event = ModelsEvent(provider=provider, models=await list_models(config))
        except LLMError as exc:
            event = ModelsEvent(provider=provider, message=str(exc))
        except ValueError:
            event = ModelsEvent(provider=provider, message=T("Invalid provider settings."))
        self._send(event)

    async def _handle_preview_voice(self, voice: str) -> None:
        await self._stop_preview()
        if self._state != ServerState.IDLE:
            self._send(
                VoicePreviewEvent(playing=False, message=T("Finish the conversation first."))
            )
            return
        self._preview_task = asyncio.create_task(self._preview_voice(voice))

    async def _stop_preview(self) -> None:
        if self._preview_task is not None:
            self._preview_task.cancel()
            await asyncio.gather(self._preview_task, return_exceptions=True)
            self._preview_task = None

    async def _preview_voice(self, voice: str) -> None:
        language = self._config.voice.language
        if language in ("", "auto"):
            language = self._language
        language = "pt" if language.startswith("pt") else "en"
        self._send(VoicePreviewEvent(playing=True, message=T("Preparing the voice…")))
        message: str = ""
        try:
            await asyncio.to_thread(speech.prepare)
            await speech.speak(shown(_PREVIEW, language), language, voice)
        except asyncio.CancelledError:
            self._send(VoicePreviewEvent(playing=False))
            raise
        except Exception as exc:
            log.warning("Voice preview failed", exc_info=True)
            message = T("Could not play this voice: {error}", error=exc)
        self._send(VoicePreviewEvent(playing=False, message=message))

    def _handle_start_audio_test(self, device: str | None) -> None:
        self._stop_audio_test()
        voice = self._config.voice.model_copy()
        if device is not None:
            voice.input_device = device.strip()
        session = AudioInputTestSession(
            voice,
            callback=lambda data: self._send_threadsafe(
                AudioTestLevelEvent(
                    rms=float(data["rms"]),
                    peak=float(data["peak"]),
                    speech_detected=bool(data["speech_detected"]),
                )
            ),
        )
        try:
            session.start()
        except AyeError as exc:
            self._show_error(str(exc))
            return
        self._audio_test = session

    def _stop_audio_test(self) -> None:
        if self._audio_test is not None:
            self._audio_test.stop()
            self._audio_test = None


def apply_settings_patch(config: AppConfig, patch: dict[str, Any]) -> AppConfig:
    """Validate and merge a partial settings dict onto *config*."""
    data = config.model_dump(mode="python")

    llm_patch = patch.get("llm")
    if isinstance(llm_patch, dict):
        llm_data = dict(data["llm"])
        if llm_patch.get("provider", config.llm.provider) != config.llm.provider:
            llm_data.update(api_key="", api_key_env="", model="", base_url="")
        if llm_patch.get("base_url", llm_data["base_url"]) != llm_data["base_url"]:
            llm_data.update(api_key="", api_key_env="")
        for key in ("provider", "model", "base_url", "supports_vision", "timeout_seconds"):
            if key in llm_patch and llm_patch[key] is not None:
                llm_data[key] = llm_patch[key]
        if "api_key" in llm_patch and llm_data["provider"] not in SUBSCRIPTIONS | {"codex"}:
            raw_key = str(llm_patch["api_key"] or "").strip()
            if raw_key:
                llm_data["api_key"] = raw_key

        data["llm"] = llm_data

    voice_patch = patch.get("voice")
    if isinstance(voice_patch, dict):
        voice_data = dict(data["voice"])
        for key in (
            "mode",
            "whisper_model",
            "language",
            "voice",
            "input_device",
            "auto_finish",
            "silence_timeout_ms",
            "voice_activity_threshold",
        ):
            if key in voice_patch and voice_patch[key] is not None:
                voice_data[key] = voice_patch[key]
        data["voice"] = voice_data

    safety_patch = patch.get("safety")
    if isinstance(safety_patch, dict):
        safety_data = dict(data["safety"])
        for key in ("command_approval", "working_directory", "timeout_seconds"):
            if key in safety_patch and safety_patch[key] is not None:
                safety_data[key] = safety_patch[key]
        data["safety"] = safety_data

    return AppConfig.model_validate(data)


class DesktopServer:
    """WebSocket server hosting a single shared DesktopController."""

    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self._controller = DesktopController(config)
        self._clients: set[Any] = set()
        self._server: Any = None
        self._token = secrets.token_urlsafe(32)
        self._owner: Any = None
        self._reminders_task: asyncio.Task[None] | None = None

    @property
    def controller(self) -> DesktopController:
        return self._controller

    def _authorize(self, connection: Any, request: Any) -> Any:
        headers = request.headers.get_all("Authorization")
        if len(headers) != 1 or not secrets.compare_digest(
            headers[0].encode(), f"Bearer {self._token}".encode()
        ):
            return connection.respond(401, "Authorization required")
        return None

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        if self._config.server.host not in {"localhost", "127.0.0.1", "::1"}:
            raise AyeError("The desktop server must listen on loopback.")
        self._controller.set_broadcast(self._broadcast, loop)
        self._reminders_task = asyncio.create_task(self._controller.reminders.run())
        self._server = await websockets.serve(
            self._handle_client,
            self._config.server.host,
            self._config.server.port,
            process_request=self._authorize,
            origins=[None],
        )
        directory = user_runtime_path("aye", ensure_exists=True)
        directory.chmod(0o700)
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as token:
            token.write(self._token.encode())
        os.replace(token.name, directory / "token")
        log.info(
            "Aye server listening on ws://%s:%d",
            self._config.server.host,
            self._config.server.port,
        )

    async def stop(self) -> None:
        if self._reminders_task is not None:
            self._reminders_task.cancel()
        await self._controller._handle_cancel()
        self._controller._stop_audio_test()
        self._controller._clear_screens()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    def _broadcast(self, event: BackendEvent) -> None:
        payload = serialize_event(event)
        for ws in list(self._clients):
            asyncio.create_task(self._safe_send(ws, payload))

    async def _safe_send(self, ws: Any, payload: str) -> None:
        try:
            await ws.send(payload)
        except Exception:
            self._clients.discard(ws)

    async def _handle_client(self, websocket: Any) -> None:
        self._clients.add(websocket)
        try:
            await websocket.send(serialize_event(StateEvent(state=self._controller.state.value)))
            await websocket.send(serialize_event(self._controller._settings_event()))
            await websocket.send(serialize_event(self._controller.session()))
            async for message in websocket:
                if isinstance(message, str):
                    cmd = parse_client_command(message)
                    if isinstance(
                        cmd,
                        (
                            StartConversationCommand,
                            StartRecordingCommand,
                            SetDesktopCommand,
                            CaptureScreenCommand,
                            SubmitPromptCommand,
                            RunCommandDirectCommand,
                        ),
                    ):
                        if (
                            self._owner is not None
                            and websocket != self._owner
                            and self._controller.state != ServerState.IDLE
                        ):
                            continue
                        self._owner = websocket
                    await self._controller.handle_command(message)
        except websockets.ConnectionClosed:
            pass
        finally:
            self._clients.discard(websocket)
            if websocket is self._owner:
                self._owner = None
                await self._controller._handle_cancel()
                self._controller._clear_screens()


def run_server(host: str | None = None, port: int | None = None) -> None:
    """Start the local WebSocket server (blocking)."""
    logging.basicConfig(level=logging.INFO, format="[aye] %(levelname)s: %(message)s")
    set_language(system_language())  # Until the extension says what the user chose.
    config = load_config(auto_detect=True, probe_local=True)
    if host:
        config.server.host = host
    if port is not None:
        config.server.port = port

    async def _run() -> None:
        server = DesktopServer(config)
        await server.start()
        await accessibility.enable()
        try:
            await asyncio.Future()
        finally:
            await server.stop()

    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_run())


__all__ = [
    "DesktopController",
    "DesktopServer",
    "LLMConfig",
    "ServerState",
    "apply_settings_patch",
    "run_server",
]
