import asyncio
import json
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from vox2ai import subscriptions
from vox2ai.config import LLMConfig
from vox2ai.errors import LLMError


def stream(*events):
    reader = asyncio.StreamReader()
    reader.feed_data(b"".join(json.dumps(event).encode() + b"\n" for event in events))
    reader.feed_eof()
    return reader


@pytest.mark.parametrize(
    ("provider", "executable", "model", "events"),
    [
        (
            "gemini",
            "agy",
            "gemini-helium-low",
            [
                {
                    "event": "step_update",
                    "step_update": {
                        "step_type": "agent_response",
                        "text_delta": "OK",
                    },
                },
                {"event": "result", "result": {"status": "SUCCESS", "response": "OK"}},
            ],
        ),
        (
            "claude",
            "claude",
            "sonnet",
            [
                {"type": "stream_event", "event": {"delta": {"type": "text_delta", "text": "OK"}}},
                {"type": "result", "subtype": "success", "result": "OK"},
            ],
        ),
        (
            "opencode",
            "opencode",
            "opencode-go/kimi-k3",
            [{"type": "text", "part": {"text": "OK"}}, {"type": "step_finish"}],
        ),
    ],
)
async def test_subscription_turn(monkeypatch, provider, executable, model, events):
    process = Mock(stdout=stream(*events), stdin=Mock(drain=AsyncMock()), returncode=0)
    process.wait = AsyncMock(return_value=0)

    async def spawn(*args, **kwargs):
        if provider == "gemini":
            assert args[0] == "/bin/bwrap"
            assert args[args.index("--") + 1] == f"/bin/{executable}"
        else:
            assert args[0] == f"/bin/{executable}"
        assert args[args.index("--model") + 1] == model
        assert not list(Path(kwargs["cwd"]).iterdir())
        assert "private prompt" not in " ".join(args)
        assert "ANTHROPIC_API_KEY" not in kwargs["env"]
        assert "OPENCODE_API_KEY" not in kwargs["env"]
        assert kwargs["stderr"] == subprocess.DEVNULL
        if provider == "claude":
            assert args[args.index("--tools") + 1] == ""
            assert "--strict-mcp-config" in args
            assert "--safe-mode" in args
        elif provider == "gemini":
            settings = json.loads(args[args.index("--settings") + 1])
            assert settings["toolPermission"] == "strict"
            assert "command(*)" in settings["permissions"]["deny"]
            assert "--no-server" in args
        else:
            assert "--pure" in args
            assert json.loads(kwargs["env"]["OPENCODE_PERMISSION"]) == {"*": "deny"}
            assert kwargs["env"]["XDG_CONFIG_HOME"] == kwargs["cwd"]
        return process

    monkeypatch.setenv("ANTHROPIC_API_KEY", "synthetic")
    monkeypatch.setenv("OPENCODE_API_KEY", "synthetic")
    monkeypatch.setattr(subscriptions.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(subscriptions, "_probe", Mock(return_value=(True, "ready")))
    monkeypatch.setattr(subscriptions, "_check_opencode", Mock())
    monkeypatch.setattr(subscriptions.asyncio, "create_subprocess_exec", spawn)
    deltas = []
    config = LLMConfig.model_construct(provider=provider, model="", timeout_seconds=5)
    reply = await subscriptions.run_subscription(
        config, [{"role": "user", "content": "private prompt"}], deltas.append
    )
    assert reply == "OK"
    assert deltas == ["OK"]
    assert b"private prompt" in process.stdin.write.call_args.args[0]
    process.stdin.close.assert_called_once()


@pytest.mark.parametrize("content", [[{"type": "image_url"}], {"unexpected": "object"}])
def test_non_text_content_rejected(content):
    with pytest.raises(LLMError, match="text content only"):
        subscriptions._prompt([{"role": "user", "content": content}])


def test_rejects_tool_history_and_external_model():
    with pytest.raises(LLMError, match="without tool calls"):
        subscriptions._prompt([{"role": "assistant", "tool_calls": [{"id": "one"}]}])
    with pytest.raises(LLMError, match="OpenCode Go"):
        subscriptions._request("opencode", "anthropic/sonnet", "prompt")


@pytest.mark.parametrize(
    ("provider", "event"),
    [
        ("opencode", {"type": "tool_use", "part": {"text": "private tool output"}}),
        ("gemini", {"event": "step_update", "step_update": {"step_type": "tool"}}),
        ("claude", {"type": "stream_event", "event": {"content_block": {"type": "tool_use"}}}),
    ],
)
async def test_native_tool_events_abort(provider, event):
    delta = Mock()
    with pytest.raises(LLMError, match="native tool call"):
        await subscriptions._read_turn(provider, stream(event), delta)
    delta.assert_not_called()


async def test_provider_error_does_not_leak_raw_diagnostics():
    delta = Mock()
    events = stream({"type": "error", "error": {"message": "synthetic secret"}})
    with pytest.raises(LLMError, match="did not complete") as error:
        await subscriptions._read_turn("opencode", events, delta)
    assert "synthetic secret" not in str(error.value)
    delta.assert_not_called()


async def test_opencode_rejected_key_explains_renewal():
    events = stream({"type": "error", "error": {"name": "APIError", "data": {"statusCode": 401}}})
    with pytest.raises(LLMError, match="create a new one"):
        await subscriptions._read_turn("opencode", events, Mock())


def test_claude_probe_requires_native_account(monkeypatch):
    monkeypatch.setattr(subscriptions.shutil, "which", lambda name: f"/bin/{name}")
    run = Mock(return_value=Mock(returncode=0, stdout=b'{"authMethod":"api_key"}'))
    monkeypatch.setattr(subscriptions.subprocess, "run", run)
    assert not subscriptions.check_subscription("claude")[0]
    run.return_value.stdout = b'{"authMethod":"claude.ai"}'
    assert subscriptions.check_subscription("claude")[0]
    assert run.call_args.args[0] == ["/bin/claude", "auth", "status"]


def test_gemini_customizations_are_hidden(monkeypatch, tmp_path):
    profile = tmp_path / ".gemini"
    (profile / "config").mkdir(parents=True)
    (profile / "config/hooks.json").touch()
    (profile / "GEMINI.md").touch()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(subscriptions.shutil, "which", lambda name: f"/bin/{name}")
    command = subscriptions._gemini_command("/bin/agy", "/work")
    mounts = list(zip(command, command[1:], strict=False))
    assert ("--tmp-overlay", str(profile)) in mounts
    for hidden in (profile / "config", profile / "skills", tmp_path / ".agents"):
        assert ("--tmpfs", str(hidden)) in mounts
    assert ("/dev/null", str(profile / "GEMINI.md")) in mounts


def test_gemini_requires_bubblewrap(monkeypatch):
    monkeypatch.setattr(
        subscriptions.shutil, "which", lambda name: None if name == "bwrap" else f"/bin/{name}"
    )
    run = Mock()
    monkeypatch.setattr(subscriptions.subprocess, "run", run)
    ready, detail = subscriptions.check_subscription("gemini")
    assert not ready
    assert "Bubblewrap" in detail
    run.assert_not_called()


async def test_timeout_kills_owned_process_group(monkeypatch):
    process = Mock(stdout=asyncio.StreamReader(), stdin=Mock(drain=AsyncMock()), returncode=None)
    process.communicate = AsyncMock()
    kill_group = Mock()
    monkeypatch.setattr(subscriptions.os, "killpg", kill_group)
    monkeypatch.setattr(subscriptions, "_check_opencode", Mock())
    monkeypatch.setattr(subscriptions.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(
        subscriptions.asyncio, "create_subprocess_exec", AsyncMock(return_value=process)
    )
    config = LLMConfig.model_construct(provider="opencode", model="", timeout_seconds=0.01)
    with pytest.raises(LLMError, match="timed out"):
        await subscriptions.run_subscription(config, [{"role": "user", "content": "hi"}], Mock())
    kill_group.assert_called_once_with(process.pid, subscriptions.signal.SIGKILL)
    process.communicate.assert_awaited_once()
