"""Local WebSocket backend controller for vox2ai."""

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

from vox2ai import live_voice, speech
from vox2ai.agent import AgentLoop, ApprovalRequest, build_default_registry
from vox2ai.audio_input import list_input_devices
from vox2ai.audio_test import AudioInputTestSession
from vox2ai.commands import classify_command_risk, is_blocked, run_command
from vox2ai.config import AppConfig, LLMConfig, load_config, save_config
from vox2ai.conversation import ConversationMemory
from vox2ai.desktop_control import DESKTOP_TOOL_NAMES, DesktopControl
from vox2ai.desktop_protocol import (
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
    ProviderTestResultEvent,
    RunCommandDirectCommand,
    ScreenReadyEvent,
    SessionEvent,
    SetDesktopCommand,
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
    parse_client_command,
    serialize_event,
)
from vox2ai.errors import LLMError, NoSpeechError, Vox2AIError
from vox2ai.llm import LLMClient
from vox2ai.models import list_models
from vox2ai.providers import (
    SUBSCRIPTIONS,
    TEXT_ONLY,
    get_template,
    live_key,
    probe_ollama_model,
    secret_id,
    test_provider_connection,
)
from vox2ai.recorder import AudioLevel, StreamingRecorder
from vox2ai.screen_context import (
    CapturedScreen,
    capture_screen,
    ocr_available,
    ocr_screen,
    screen_capture_available,
)
from vox2ai.secrets import get_secret_store
from vox2ai.settings import needs_setup, sanitize_config
from vox2ai.stt import last_speech_age, load_model, transcribe_audio

log = logging.getLogger("vox2ai")

_SPEECH_CHECK_SECONDS = 0.2
_NO_SPEECH_SECONDS = 60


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
        self._tools = build_default_registry(config.safety)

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
        self._approval_is_desktop = False
        self._desktop_allowed: int | None = None

        self._recorder: StreamingRecorder | None = None
        self._last_speech_at = 0.0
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

    def _send(self, event: BackendEvent) -> None:
        if isinstance(event, ErrorEvent):
            log.warning("Shown to user: %s", event.message)
        if self._broadcast is not None:
            self._broadcast(event)

    def _send_threadsafe(self, event: BackendEvent) -> None:
        if self._loop is not None and self._broadcast is not None:
            self._loop.call_soon_threadsafe(self._broadcast, event)

    def _set_state(self, state: ServerState, message: str = "") -> None:
        if state == ServerState.IDLE and self._voice:
            self._voice = False
            self._send(self.session())
        self._state = state
        self._send(StateEvent(state=state.value, message=message))

    def session(self) -> SessionEvent:
        return SessionEvent(voice=self._voice, desktop=self._desktop)

    def _settings_event(self) -> SettingsEvent:
        try:
            devices = list_input_devices()
        except Exception:
            devices = []
        return SettingsEvent(
            config=sanitize_config(self._config),
            audio_devices=devices,
            capabilities={
                "voice": bool(devices),
                "tts": self._config.voice.mode != "local" or speech.available(),
                "screen": screen_capture_available(),
                "ocr": ocr_available(),
            },
        )

    def _rebuild_clients(self) -> None:
        self._llm = LLMClient(self._config.llm)
        self._tools = build_default_registry(self._config.safety)

    # ── Command dispatch ──────────────────────────────────────

    async def handle_command(self, raw: str) -> None:
        cmd = parse_client_command(raw)
        if cmd is None:
            self._send(ErrorEvent(message="Invalid command payload."))
            return

        if isinstance(cmd, StartConversationCommand):
            if self._state != ServerState.IDLE:
                return
            if self._config.voice.mode != "local":
                self._start_live()
                return
            if not speech.available():
                self._send(ErrorEvent(message="Install espeak-ng or configure Piper to talk."))
                return
            self._voice = True
            self._send(self.session())
            await self._handle_start_recording()
        elif isinstance(cmd, InterruptCommand):
            if self._live:
                await self._handle_cancel()
                self._start_live()
            elif self._voice and self._state == ServerState.SPEAKING:
                await self._handle_cancel()
                self._voice = True
                self._send(self.session())
                await self._handle_start_recording()
        elif isinstance(cmd, SetDesktopCommand):
            if not cmd.enabled and self._desktop:
                await self._handle_cancel()
            elif self._state == ServerState.IDLE and cmd.enabled:
                if self._config.llm.provider in TEXT_ONLY:
                    name = get_template(self._config.llm.provider).display_name
                    self._send(
                        ErrorEvent(
                            message=f"{name} works for text chat only. "
                            "Choose another provider in Settings for desktop control."
                        )
                    )
                elif not self._config.llm.supports_vision:
                    self._send(
                        ErrorEvent(
                            message="Desktop control needs supports_vision = true in config.toml."
                        )
                    )
                else:
                    self._desktop = True
            self._send(self.session())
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

    # ── Voice recording ───────────────────────────────────────

    def _start_live(self) -> None:
        mode = self._config.voice.mode
        key = live_key(mode, self._config.llm)
        if not key:
            var = "GEMINI_API_KEY" if mode == "gemini_live" else "OPENAI_API_KEY"
            self._send(ErrorEvent(message=f"Set {var} in the backend environment for live voice."))
            return
        self._stop_audio_test()
        self._generation += 1
        self._live = self._voice = True
        self._desktop = False
        self._send(self.session())
        self._set_state(ServerState.THINKING, "Connecting to live voice…")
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
                self._send(
                    ErrorEvent(
                        message="Live voice failed. " + str(exc).replace(key, "[hidden]")[:240]
                    )
                )
        finally:
            if generation == self._generation:
                self._active_task = None
                self._live = False
                self._set_state(ServerState.IDLE)

    async def _handle_start_recording(self, *, resume: bool = False, prefix: bytes = b"") -> None:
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
        self._generation += 1
        generation = self._generation
        self._last_speech_at = time.monotonic()
        self._speech_detected = bool(prefix)
        self._speaking = False

        recorder = StreamingRecorder(
            prefix=prefix,
            sample_rate=self._config.voice.sample_rate,
            min_duration_seconds=self._config.voice.min_duration_seconds,
            min_rms=self._config.voice.min_rms,
            input_device=self._config.voice.input_device,
            on_audio_level=lambda lvl: self._on_audio_level(lvl, generation),
        )
        try:
            recorder.start()
        except Vox2AIError as exc:
            self._send(ErrorEvent(message=str(exc)))
            self._set_state(ServerState.IDLE)
            return

        self._recorder = recorder
        self._set_state(ServerState.LISTENING, "Listening...")
        self._watch_task = asyncio.create_task(self._watch_speech(recorder, generation))
        # Load the model while the user talks, not after.
        self._preload_task = asyncio.create_task(self._preload_model())

    async def _preload_model(self) -> None:
        with contextlib.suppress(Exception):  # Transcription reports the real error.
            await asyncio.to_thread(load_model, self._config.voice.whisper_model)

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
                samples = recorder.recent(1.0)
                age = await asyncio.to_thread(last_speech_age, samples, voice.sample_rate)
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
            if self._speech_detected and silence * 1000 >= self._config.voice.silence_timeout_ms:
                await self._finish_recording(generation)
                return
            if not self._speech_detected and silence >= _NO_SPEECH_SECONDS:
                await self._handle_cancel()
                return

    async def _handle_stop_recording(self) -> None:
        if self._state != ServerState.LISTENING:
            return
        asyncio.create_task(self._finish_recording(self._generation))

    async def _finish_recording(self, generation: int) -> None:
        if generation != self._generation or self._recorder is None:
            return
        recorder = self._recorder
        self._recorder = None
        self._set_state(ServerState.TRANSCRIBING, "Transcribing...")

        recorded = None
        try:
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
                self._send(ErrorEvent(message=str(exc)))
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
        await self._start_prompt_task(text, screen_context_id=None)

    # ── Unified Prompt & Agent Execution ──────────────────────

    async def _handle_submit_prompt(
        self,
        text: str,
        screen_context_id: str | None = None,
    ) -> None:
        cleaned = text.strip()
        if not cleaned:
            self._send(ErrorEvent(message="Empty prompt."))
            return
        if self._state != ServerState.IDLE:
            self._send(ErrorEvent(message="Busy — wait or cancel the current request."))
            return
        await self._start_prompt_task(cleaned, screen_context_id=screen_context_id)

    async def _start_prompt_task(
        self,
        prompt: str,
        screen_context_id: str | None,
    ) -> None:
        if self._config.llm.provider != "codex" and needs_setup(self._config):
            self._send(ErrorEvent(message="Configure an AI provider or start local Ollama first."))
            self._send(self._settings_event())
            self._set_state(ServerState.IDLE)
            return

        self._generation += 1
        generation = self._generation
        self._answer_started = False
        self._suppress_delta = False
        self._set_state(ServerState.THINKING, "Thinking...")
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
                answer = await self._run_agent(prompt, history, generation)

            if generation != self._generation:
                return

            self._conversation.append("user", prompt)
            self._conversation.append("assistant", answer)
            if not self._answer_started:
                self._delta(answer, generation)
            self._send(AnswerDoneEvent(text=answer))
            self._active_agent = None
            if self._voice:
                self._set_state(ServerState.SPEAKING, "Speaking…")
                prefix = bytearray()
                await speech.speak_interruptible(
                    answer, self._language, self._config.voice.input_device, prefix
                )
                if generation == self._generation:
                    self._active_task = None
                    await self._handle_start_recording(resume=True, prefix=bytes(prefix))
            else:
                self._set_state(ServerState.IDLE)
        except asyncio.CancelledError:
            return
        except Vox2AIError as exc:
            if generation == self._generation:
                self._send(ErrorEvent(message=str(exc)))
                self._set_state(ServerState.IDLE)
        except Exception as exc:
            log.exception("Unexpected agent error")
            if generation == self._generation:
                self._send(ErrorEvent(message=f"Internal error: {exc}"))
                self._set_state(ServerState.IDLE)
        finally:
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
        desktop = DesktopControl() if self._desktop else None
        agent = AgentLoop(
            desktop=desktop,
            screen_context=screen_context,
            spoken=self._voice,
            on_delta=lambda delta: self._delta(delta, generation),
            llm_client=self._llm,
            tool_registry=self._tools,
            safety=self._config.safety,
            on_tool_start=lambda tool, summary: self._send(
                ToolStartedEvent(tool=tool, summary=summary)
            ),
            on_tool_finish=lambda tool, ok, summary, out: self._send(
                ToolFinishedEvent(tool=tool, success=ok, summary=summary, output=out)
            ),
            request_approval=lambda req: self._await_user_approval(req, generation),
        )
        self._active_agent = agent
        try:
            return await agent.run(prompt, history=history, image=image)
        finally:
            if desktop:
                await desktop.close()
                self._desktop = False
                self._send(self.session())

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
            raise Vox2AIError("Enable vision or install Tesseract to read screenshots.")
        ocr_text = await asyncio.to_thread(
            ocr_screen, screen.image_path, self._config.voice.language
        )
        if isinstance(ocr_text, Vox2AIError):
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
        self._approval_is_desktop = desktop

        self._set_state(ServerState.APPROVAL_REQUIRED, "Approval required")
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
        try:
            approved = await future
        finally:
            if self._approval_future is future:
                self._approval_future = None

        if generation == self._generation:
            self._set_state(ServerState.THINKING, "Running..." if approved else "Thinking...")
        return approved

    def _resolve_approval(self, approved: bool, *, for_task: bool = False) -> None:
        if self._approval_future is not None and not self._approval_future.done():
            if approved and for_task and self._approval_is_desktop:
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
                    detail="Blocked by safety policy.",
                    blocked=True,
                )
            )
            return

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
                detail=f"Working directory: {self._config.safety.working_directory}",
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
            out = result.stdout.strip() or result.stderr.strip() or f"Exited {result.exit_code}"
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
                self._send(ErrorEvent(message=str(exc)))
                self._set_state(ServerState.IDLE)
        finally:
            if generation == self._generation:
                self._active_task = None

    def _delta(self, delta: str, generation: int) -> None:
        if not delta or generation != self._generation or self._suppress_delta:
            return
        if not self._answer_started:
            self._answer_started = True
            self._set_state(ServerState.ANSWERING)
            self._send(AnswerStartEvent())
        # Delay potentially private XML regions until the final sanitized answer.
        if "<" in delta:
            self._suppress_delta = True
            delta = delta.split("<", 1)[0]
        if delta:
            self._send(AnswerDeltaEvent(delta=delta))

    # ── Cancellation ──────────────────────────────────────────

    async def _handle_cancel(self) -> None:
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
        self._set_state(ServerState.IDLE)

    # ── Screen capture ────────────────────────────────────────

    async def _handle_capture_screen(self) -> None:
        generation = self._generation
        result = await capture_screen()
        if isinstance(result, Vox2AIError):
            self._send(ErrorEvent(message=str(result)))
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
            self._send(ErrorEvent(message=f"Invalid settings: {exc}"))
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
            self._send(ProviderTestResultEvent(ok=False, message="Invalid provider settings."))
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
            event = ModelsEvent(provider=provider, message="Invalid provider settings.")
        self._send(event)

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
        except Vox2AIError as exc:
            self._send(ErrorEvent(message=str(exc)))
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
            raise Vox2AIError("The desktop server must listen on loopback.")
        self._controller.set_broadcast(self._broadcast, loop)
        self._server = await websockets.serve(
            self._handle_client,
            self._config.server.host,
            self._config.server.port,
            process_request=self._authorize,
            origins=[None],
        )
        directory = user_runtime_path("vox2ai", ensure_exists=True)
        directory.chmod(0o700)
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as token:
            token.write(self._token.encode())
        os.replace(token.name, directory / "token")
        log.info(
            "vox2ai server listening on ws://%s:%d",
            self._config.server.host,
            self._config.server.port,
        )

    async def stop(self) -> None:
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
    logging.basicConfig(level=logging.INFO, format="[vox2ai] %(levelname)s: %(message)s")
    config = load_config(auto_detect=True, probe_local=True)
    if host:
        config.server.host = host
    if port is not None:
        config.server.port = port

    async def _run() -> None:
        server = DesktopServer(config)
        await server.start()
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
