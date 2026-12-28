"""Tests for the slim DesktopController and WebSocket protocol."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from vox2ai.config import AppConfig, load_config
from vox2ai.desktop_protocol import BackendEvent, parse_client_command
from vox2ai.desktop_server import DesktopController, ServerState
from vox2ai.llm import LLMResponse, ToolCall
from vox2ai.screen_context import CapturedScreen
from vox2ai.secrets import FallbackStore, set_secret_store


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    set_secret_store(FallbackStore())


def _make_controller(tmp_path: Path) -> tuple[DesktopController, list[dict[str, Any]]]:
    cfg = AppConfig()
    cfg.llm.api_key = "sk-test-1234567890"
    cfg.safety.working_directory = str(tmp_path)
    controller = DesktopController(cfg)
    events: list[dict[str, Any]] = []
    loop = asyncio.get_running_loop()
    controller.set_broadcast(lambda ev: events.append(ev.model_dump()), loop)
    return controller, events


def test_parse_client_command() -> None:
    cmd = parse_client_command('{"type": "submit_prompt", "text": "hello"}')
    assert cmd is not None
    assert cmd.type == "submit_prompt"
    assert parse_client_command("not json") is None
    assert parse_client_command('{"type": "unknown_cmd"}') is None


@pytest.mark.asyncio
async def test_submit_prompt_streams_answer_and_keeps_conversation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller, events = _make_controller(tmp_path)
    seen_histories: list[list[dict[str, Any]]] = []

    def fake_chat(
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,  # noqa: ARG001
    ) -> LLMResponse:
        seen_histories.append(list(messages))
        return LLMResponse(content=f"Reply #{len(seen_histories)}")

    monkeypatch.setattr(
        controller._llm, "stream", AsyncMock(side_effect=lambda m, t, _d: fake_chat(m, t))
    )

    await controller.handle_command(json.dumps({"type": "submit_prompt", "text": "First"}))
    assert controller._active_task is not None
    await controller._active_task

    done_events = [e for e in events if e["type"] == "answer_done"]
    assert len(done_events) == 1
    assert done_events[0]["text"] == "Reply #1"
    assert controller.state == ServerState.IDLE

    # Follow-up automatically includes turn 1 in history.
    await controller.handle_command(json.dumps({"type": "submit_prompt", "text": "Second"}))
    assert controller._active_task is not None
    await controller._active_task

    assert any(m.get("content") == "First" for m in seen_histories[1])
    assert any(m.get("content") == "Reply #1" for m in seen_histories[1])

    # Clearing resets conversation.
    await controller.handle_command(json.dumps({"type": "clear_conversation"}))
    assert controller._conversation.messages == []


@pytest.mark.asyncio
async def test_live_tool_approval_pause_and_approve(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller, events = _make_controller(tmp_path)
    responses = [
        LLMResponse(
            tool_calls=[
                ToolCall(id="tc1", name="run_command", arguments={"command": "echo hi"}),
            ]
        ),
        LLMResponse(content="Done: hi"),
    ]
    monkeypatch.setattr(controller._llm, "stream", AsyncMock(side_effect=responses))

    await controller.handle_command(json.dumps({"type": "submit_prompt", "text": "Say hi"}))

    # Wait until controller enters APPROVAL_REQUIRED.
    for _ in range(50):
        if controller.state == ServerState.APPROVAL_REQUIRED:
            break
        await asyncio.sleep(0.01)

    assert controller.state == ServerState.APPROVAL_REQUIRED
    approval_events = [e for e in events if e["type"] == "tool_approval_required"]
    assert len(approval_events) == 1
    assert approval_events[0]["command"] == "echo hi"

    await controller.handle_command(json.dumps({"type": "approve_tool"}))
    if controller._active_task is not None:
        await controller._active_task

    done = [e for e in events if e["type"] == "answer_done"]
    assert done[-1]["text"] == "Done: hi"
    assert controller.state == ServerState.IDLE


@pytest.mark.asyncio
async def test_cancel_while_waiting_for_approval(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller, _events = _make_controller(tmp_path)
    monkeypatch.setattr(
        controller._llm,
        "stream",
        AsyncMock(
            return_value=LLMResponse(
                tool_calls=[ToolCall(id="tc1", name="run_command", arguments={"command": "echo x"})]
            )
        ),
    )

    await controller.handle_command(json.dumps({"type": "submit_prompt", "text": "Run"}))
    for _ in range(50):
        if controller.state == ServerState.APPROVAL_REQUIRED:
            break
        await asyncio.sleep(0.01)
    assert controller.state == ServerState.APPROVAL_REQUIRED

    await controller.handle_command(json.dumps({"type": "cancel"}))
    assert controller.state == ServerState.IDLE
    assert controller._approval_future is None


@pytest.mark.asyncio
async def test_capture_screen_and_vision_question_cleans_temp_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    controller, events = _make_controller(tmp_path)
    img = tmp_path / "shot.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)

    async def fake_capture() -> CapturedScreen:
        return CapturedScreen(
            image_path=img, mime_type="image/png", width=800, height=600, method="portal"
        )

    monkeypatch.setattr("vox2ai.desktop_server.capture_screen", fake_capture)
    monkeypatch.setattr(
        controller._llm,
        "stream",
        AsyncMock(return_value=LLMResponse(content="I see a terminal window.")),
    )

    await controller.handle_command(json.dumps({"type": "capture_screen"}))
    ready = [e for e in events if e["type"] == "screen_ready"]
    assert len(ready) == 1
    ctx_id = ready[0]["context_id"]

    await controller.handle_command(
        json.dumps(
            {
                "type": "submit_prompt",
                "text": "What is on screen?",
                "screen_context_id": ctx_id,
            }
        )
    )
    if controller._active_task is not None:
        await controller._active_task

    done = [e for e in events if e["type"] == "answer_done"]
    assert done[-1]["text"] == "I see a terminal window."
    messages, tools, _delta = controller._llm.stream.await_args.args
    assert messages[-1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert len(tools) == 8
    assert not img.exists()


@pytest.mark.asyncio
async def test_update_settings_persists_to_config(tmp_path: Path) -> None:
    controller, events = _make_controller(tmp_path)
    await controller.handle_command(
        json.dumps(
            {
                "type": "update_settings",
                "patch": {
                    "llm": {"provider": "ollama", "model": "llama3.2"},
                    "safety": {"command_approval": "safe_only"},
                },
            }
        )
    )

    saved = load_config(auto_detect=False)
    assert saved.llm.provider == "ollama"
    assert saved.llm.model == "llama3.2"
    assert saved.safety.command_approval == "safe_only"
    assert any(e["type"] == "settings" for e in events)
    assert isinstance(BackendEvent, object)


async def wait_state(controller, state):
    async with asyncio.timeout(3):
        while controller.state != state:
            await asyncio.sleep(0.005)


async def test_handsfree_restarts_after_playback_and_interrupt(tmp_path, monkeypatch):
    from vox2ai.recorder import RecordedAudio
    from vox2ai.stt import TranscriptionResult

    controller, events = _make_controller(tmp_path)
    activity = []

    class Recorder:
        def __init__(self, **_kwargs):
            pass

        def start(self):
            activity.append("listen")

        def cancel(self):
            activity.append("cancel")

        def stop(self):
            activity.append("closed")
            return RecordedAudio(tmp_path / "voice.wav", 1.0, 0.1)

    async def speak(text, *_args):
        activity.append(text)
        try:
            if text[0] == "second":
                await asyncio.Future()
        finally:
            activity.append("silent")

    monkeypatch.setattr("vox2ai.desktop_server.StreamingRecorder", Recorder)
    monkeypatch.setattr(
        "vox2ai.desktop_server.transcribe_audio", lambda *_args: TranscriptionResult("oi", "pt")
    )
    monkeypatch.setattr("vox2ai.speech.available", lambda: True)
    monkeypatch.setattr("vox2ai.speech._play_clip", speak)
    monkeypatch.setattr(
        "vox2ai.speech._synthesize", lambda text, language, _voice: ((text, language), 1)
    )
    monkeypatch.setattr("vox2ai.speech.prepare", lambda *_args: None)
    monkeypatch.setattr("vox2ai.desktop_server._ECHO_SECONDS", 0)
    monkeypatch.setattr(
        controller._llm,
        "stream",
        AsyncMock(side_effect=[LLMResponse("first"), LLMResponse("second")]),
    )
    await controller.handle_command('{"type":"start_conversation"}')
    await controller._finish_recording(controller._generation)
    await controller._active_task
    assert controller.session().voice
    assert activity == ["listen", "closed", ("first", "pt"), "silent", "listen"]
    await controller.handle_command('{"type":"stop_recording"}')
    await wait_state(controller, ServerState.SPEAKING)
    async with asyncio.timeout(2):
        while ("second", "pt") not in activity:  # The state changes just before playback.
            await asyncio.sleep(0.001)
    await controller.handle_command('{"type":"interrupt"}')
    assert activity[-3:] == [("second", "pt"), "silent", "listen"]
    await controller.handle_command('{"type":"cancel"}')
    assert activity[-1] == "cancel"
    assert not controller.session().voice
    assert len([e for e in events if e["type"] == "answer_done"]) == 2


@pytest.mark.parametrize("approve", [True, False])
async def test_desktop_session_image_approval_and_cleanup(tmp_path, monkeypatch, approve):
    controller, events = _make_controller(tmp_path)
    desktop = AsyncMock()
    image = "data:image/png;base64,AAAA"
    desktop.execute.side_effect = [image, "Desktop step completed."]
    monkeypatch.setattr("vox2ai.desktop_server.DesktopControl", lambda **_kwargs: desktop)
    responses = [
        LLMResponse(tool_calls=[ToolCall("a", "screen", {})]),
        LLMResponse(tool_calls=[ToolCall("b", "mouse", {"action": "click", "x": 4, "y": 8})]),
        LLMResponse("ok"),
    ]
    fake = AsyncMock(side_effect=responses)
    monkeypatch.setattr(controller._llm, "stream", fake)
    await controller.handle_command('{"type":"set_desktop","enabled":true}')
    await controller.handle_command('{"type":"submit_prompt","text":"click"}')
    task = controller._active_task
    await wait_state(controller, ServerState.APPROVAL_REQUIRED)
    desktop.execute.assert_not_awaited()
    await controller.handle_command('{"type":"approve_tool"}')
    async with asyncio.timeout(2):
        while len([e for e in events if e["type"] == "tool_approval_required"]) < 2:
            await asyncio.sleep(0.005)
    assert desktop.execute.await_count == 1
    assert image in str(fake.await_args.args[0])
    assert image not in str(events)
    await controller.handle_command(
        json.dumps({"type": "approve_tool" if approve else "deny_tool"})
    )
    await task
    assert desktop.execute.await_count == (2 if approve else 1)
    desktop.close.assert_awaited_once()
    assert not controller.session().desktop


async def test_task_approval_covers_desktop_steps_only_until_the_request_ends(
    tmp_path, monkeypatch
):
    controller, events = _make_controller(tmp_path)
    desktop = AsyncMock()
    desktop.execute.return_value = "Desktop step completed."
    monkeypatch.setattr("vox2ai.desktop_server.DesktopControl", lambda **_kwargs: desktop)
    click = {"action": "click", "x": 4, "y": 8}
    responses = [
        LLMResponse(tool_calls=[ToolCall("a", "screen", {})]),
        LLMResponse(tool_calls=[ToolCall("b", "mouse", click)]),
        LLMResponse(tool_calls=[ToolCall("c", "run_command", {"command": "echo hi"})]),
        LLMResponse("ok"),
        LLMResponse(tool_calls=[ToolCall("d", "screen", {})]),
        LLMResponse("ok"),
    ]
    monkeypatch.setattr(controller._llm, "stream", AsyncMock(side_effect=responses))

    def asked():
        return [e["tool"] for e in events if e["type"] == "tool_approval_required"]

    async def request(text):
        await controller.handle_command('{"type":"set_desktop","enabled":true}')
        await controller.handle_command(json.dumps({"type": "submit_prompt", "text": text}))
        return controller._active_task

    task = await request("first")
    await wait_state(controller, ServerState.APPROVAL_REQUIRED)
    await controller.handle_command('{"type":"approve_tool","for_task":true}')
    async with asyncio.timeout(3):
        while len(asked()) < 2:
            await asyncio.sleep(0.005)
    # The click ran without a prompt. The command still asks, and cannot be widened.
    assert asked() == ["screen", "run_command"]
    assert desktop.execute.await_count == 2
    await controller.handle_command('{"type":"approve_tool","for_task":true}')
    await task

    task = await request("second")
    await wait_state(controller, ServerState.APPROVAL_REQUIRED)
    assert asked()[-1] == "screen" and len(asked()) == 3
    await controller.handle_command('{"type":"deny_tool"}')
    await task


async def test_real_authenticated_socket_and_early_stream(tmp_path, monkeypatch):
    import websockets
    from websockets.exceptions import InvalidStatus

    from vox2ai.desktop_server import DesktopServer

    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr("vox2ai.desktop_server.list_input_devices", lambda: [])
    config = AppConfig()
    config.server.port = 0
    config.llm.api_key = "mock"
    server = DesktopServer(config)
    resume = asyncio.Event()

    async def stream(_messages, _tools, delta):
        delta("hello")
        await resume.wait()
        return LLMResponse("hello world")

    monkeypatch.setattr(server.controller._llm, "stream", stream)
    await server.start()
    try:
        port = server._server.sockets[0].getsockname()[1]
        url = f"ws://127.0.0.1:{port}"
        path = tmp_path / "vox2ai" / "token"
        assert path.stat().st_mode & 0o777 == 0o600
        with pytest.raises(InvalidStatus) as exc:
            await websockets.connect(url)
        assert exc.value.response.status_code == 401
        headers = {"Authorization": "Bearer " + path.read_text()}
        async with websockets.connect(url, additional_headers=headers) as ws:
            await ws.send('{"type":"submit_prompt","text":"hi"}')
            async with asyncio.timeout(3):
                while True:
                    event = json.loads(await ws.recv())
                    if event["type"] == "answer_delta":
                        assert event["delta"] == "hello"
                        resume.set()
                    if event["type"] == "answer_done":
                        assert event["text"] == "hello world"
                        break
    finally:
        await server.stop()


async def test_real_gjs_connection(tmp_path, monkeypatch):
    import shutil

    from vox2ai.desktop_server import DesktopServer

    if not shutil.which("gjs"):
        pytest.skip("GNOME JavaScript runtime unavailable")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr("vox2ai.desktop_server.list_input_devices", lambda: [])
    cfg = AppConfig()
    cfg.server.port = 0
    server = DesktopServer(cfg)
    await server.start()
    try:
        port = server._server.sockets[0].getsockname()[1]
        module = (Path(__file__).parents[1] / "gnome-extension/lib/connection.js").as_uri()
        script = tmp_path / "test.js"
        script.write_text(f"""
import GLib from 'gi://GLib';
import {{Connection}} from '{module}';
const conn=new Connection('127.0.0.1',{port});
const loop=new GLib.MainLoop(null,false);
conn.onEvent((type,event)=>{{
    if(type==='event' && event.type==='session') {{
        print('session received');
        loop.quit();
    }}
}});
GLib.timeout_add(GLib.PRIORITY_DEFAULT,3000,()=>{{loop.quit();return false;}});
conn.connect();
loop.run();
conn.disconnect();
""")
        proc = await asyncio.create_subprocess_exec(
            "gjs",
            "-m",
            str(script),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        output, _ = await proc.communicate()
        assert b"session received" in output, output.decode()
    finally:
        await server.stop()


async def test_codex_uses_shared_approval_gate(tmp_path, monkeypatch):
    controller, events = _make_controller(tmp_path)
    controller.config.llm.provider = "codex"
    path = tmp_path / "never-written"

    async def account(config, messages, tools, call_tool, on_delta):
        assert config.provider == "codex" and messages[-1]["content"].startswith("save\n")
        assert len(tools) == 8
        result = await call_tool(
            ToolCall("id", "write_file", {"path": str(path), "content": "abc"})
        )
        assert "declined" in result
        on_delta("Stopped")
        return "Stopped"

    monkeypatch.setattr("vox2ai.accounts.run_account", account)
    await controller.handle_command('{"type":"submit_prompt","text":"save"}')
    task = controller._active_task
    await wait_state(controller, ServerState.APPROVAL_REQUIRED)
    await controller.handle_command('{"type":"deny_tool"}')
    await task
    assert not path.exists()
    assert any(e["type"] == "answer_done" and e["text"] == "Stopped" for e in events)


@pytest.mark.parametrize("provider", ["gemini", "opencode"])
async def test_subscription_dispatch(tmp_path, monkeypatch, provider):
    controller, events = _make_controller(tmp_path)
    controller.config.llm.provider = provider

    async def reply(config, messages, delta):
        assert config.provider == provider
        assert [m["role"] for m in messages] == ["user"]
        assert messages[0]["content"].startswith("test\n\n[Local time: ")
        delta("ok")
        return "ok"

    monkeypatch.setattr("vox2ai.subscriptions.run_subscription", reply)
    await controller.handle_command('{"type":"submit_prompt","text":"test"}')
    await controller._active_task
    assert any(e["type"] == "answer_done" and e["text"] == "ok" for e in events)


@pytest.mark.parametrize(
    "mode,var", [("gemini_live", "GEMINI_API_KEY"), ("openai_realtime", "OPENAI_API_KEY")]
)
async def test_live_voice_lifecycle(tmp_path, monkeypatch, mode, var):
    controller, events = _make_controller(tmp_path)
    controller.config.voice.mode = mode
    monkeypatch.setenv(var, "private-key")
    stopped = asyncio.Event()

    async def live(provider, key, device, callback):
        assert (provider, key, device) == (mode, "private-key", "")
        callback("state", "listening")
        callback("transcript", "hi")
        callback("state", "speaking")
        callback("answer", "hello")
        try:
            await asyncio.Future()
        finally:
            stopped.set()

    monkeypatch.setattr("vox2ai.live_voice.run_live", live)
    await controller.handle_command('{"type":"start_conversation"}')
    await wait_state(controller, ServerState.SPEAKING)
    await controller.handle_command('{"type":"cancel"}')
    assert stopped.is_set() and not controller.session().voice
    assert any(e["type"] == "answer_done" and e["text"] == "hello" for e in events)
    assert "private-key" not in str(events)


def test_provider_switch_does_not_forward_credentials(monkeypatch):
    from vox2ai.desktop_server import apply_settings_patch
    from vox2ai.providers import resolve_api_key

    monkeypatch.setenv("OPENAI_API_KEY", "private")
    cfg = AppConfig()
    cfg.llm.api_key = "explicit"
    cfg.llm.base_url = "https://original.invalid/v1"
    for provider in ("codex", "ollama", "custom", "openrouter", "gemini", "claude", "opencode"):
        result = apply_settings_patch(cfg, {"llm": {"provider": provider}})
        assert not result.llm.base_url
        assert not resolve_api_key(result.llm)


@pytest.mark.parametrize(("provider", "allowed"), [("claude", True), ("gemini", False)])
async def test_desktop_control_depends_on_provider_tools(tmp_path, provider, allowed):
    controller, events = _make_controller(tmp_path)
    controller._config.llm.provider = provider
    await controller.handle_command('{"type":"set_desktop","enabled":true}')
    assert controller._desktop is allowed
    assert any("text chat only" in e.get("message", "") for e in events) is not allowed
