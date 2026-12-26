"""Offline account-provider protocol, isolation and cancellation checks."""

import asyncio
import json
import subprocess
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from vox2ai import accounts
from vox2ai.config import AppConfig, LLMConfig, _auto_detect_llm
from vox2ai.errors import LLMError
from vox2ai.providers import resolve_api_key


class FakeTransport:
    def __init__(self, events: list[dict[str, Any]]) -> None:
        self.events = events
        self.sent: list[dict[str, Any]] = []
        self.requests: dict[str, Any] = {}
        self.closed = False

    async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.requests[method] = params
        return {
            "initialize": {},
            "account/read": {"account": {"type": "chatgpt"}},
            "thread/start": {"thread": {"id": "thread"}},
        }[method]

    async def send(self, message: dict[str, Any]) -> None:
        self.sent.append(message)

    async def receive(self) -> dict[str, Any]:
        if self.events:
            return self.events.pop(0)
        await asyncio.Future()
        raise AssertionError("unreachable")

    async def reject(self, message: dict[str, Any]) -> None:
        await self.send({"id": message["id"], "error": {"code": -32601}})

    async def close(self) -> None:
        self.closed = True


def event(method: str, **params: Any) -> dict[str, Any]:
    return {"method": method, "params": {"threadId": "thread", **params}}


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeTransport:
    transport = FakeTransport([])
    monkeypatch.setattr(accounts.shutil, "which", lambda _: "/fake/codex")
    monkeypatch.setattr(accounts, "_check_isolation", lambda _: None)
    monkeypatch.setattr(accounts, "_open_transport", AsyncMock(return_value=transport))
    return transport


async def test_stream_tools_images_and_isolation(fake: FakeTransport) -> None:
    native = event("item/commandExecution/requestApproval", command="touch /tmp/bypass")
    native["id"] = 77
    tool = event("item/tool/call", tool="screen", arguments={}, callId="call", turnId="turn")
    tool["id"] = 78
    fake.events = [
        native,
        tool,
        event("item/agentMessage/delta", delta="Hello"),
        event("item/agentMessage/delta", delta=" world"),
        event("turn/completed", turn={"status": "completed"}),
    ]
    image = "data:image/png;base64,AAAA"
    callback = AsyncMock(return_value=image)
    deltas: list[str] = []
    result = await accounts.run_account(
        LLMConfig(provider="codex"),
        [
            {"role": "system", "content": "Instructions"},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Look"},
                    {"type": "image_url", "image_url": {"url": image}},
                ],
            },
        ],
        [{"type": "function", "function": {"name": "screen", "parameters": {"type": "object"}}}],
        callback,
        deltas.append,
    )
    assert result == "Hello world" and deltas == ["Hello", " world"]
    params = fake.requests["thread/start"]
    assert params["isolatedDynamicTools"] is True
    assert params["ephemeral"] is True and params["sandbox"] == "read-only"
    assert params["environments"] == [] and params["approvalsReviewer"] == "user"
    assert params["baseInstructions"] == "Instructions"
    assert params["developerInstructions"]
    assert fake.requests["account/read"] == {"refreshToken": False}
    assert {"type": "image", "url": image} in fake.sent[1]["params"]["input"]
    assert fake.sent[2]["id"] == 77 and "error" in fake.sent[2]
    assert fake.sent[3]["result"]["contentItems"] == [{"type": "inputImage", "imageUrl": image}]
    assert callback.await_args.args[0].name == "screen"
    assert fake.closed


async def test_unknown_dynamic_tool_never_executes(fake: FakeTransport) -> None:
    request = event("item/tool/call", tool="run_command", arguments={}, callId="call")
    request["id"] = 1
    fake.events = [request, event("turn/completed", turn={"status": "completed"})]
    callback = AsyncMock()
    await accounts.run_account(LLMConfig(provider="codex"), [], [], callback, lambda _: None)
    callback.assert_not_called()
    assert "error" in fake.sent[-1]


async def test_cancellation_closes_transport(fake: FakeTransport) -> None:
    task = asyncio.create_task(
        accounts.run_account(LLMConfig(provider="codex"), [], [], AsyncMock(), lambda _: None)
    )
    for _ in range(100):
        if fake.sent:
            break
        await asyncio.sleep(0.001)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert fake.closed


async def test_timeout_closes_transport(fake: FakeTransport) -> None:
    with pytest.raises(LLMError, match="timed out"):
        await accounts.run_account(
            LLMConfig(provider="codex", timeout_seconds=1), [], [], AsyncMock(), lambda _: None
        )
    assert fake.closed


async def test_errors_do_not_expose_server_secrets(fake: FakeTransport) -> None:
    fake.events = [{"id": "turn", "error": {"message": "secret-token"}}]
    with pytest.raises(LLMError) as error:
        await accounts.run_account(LLMConfig(provider="codex"), [], [], AsyncMock(), lambda _: None)
    assert "secret-token" not in str(error.value)
    assert fake.closed


def test_detection_and_explicit_provider_preservation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setattr("vox2ai.providers.resolve_api_key", lambda _: "")
    monkeypatch.setattr(accounts, "probe_account", lambda: True)
    assert _auto_detect_llm(AppConfig(), probe_local=False).llm.provider == "codex"
    cfg = AppConfig(llm=LLMConfig(provider="custom", base_url="http://localhost:9999"))
    assert _auto_detect_llm(cfg).llm.provider == "custom"


def test_codex_never_resolves_api_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    store = Mock(side_effect=AssertionError("must not read credentials"))
    monkeypatch.setattr("vox2ai.providers.get_secret_store", store)
    assert resolve_api_key(LLMConfig(provider="codex", api_key="secret"), "override") == ""


@pytest.mark.parametrize(
    "status,expected",
    [
        (b"Logged in using ChatGPT", True),
        (b"Logged in using an API key: secret", False),
        (b"Not logged in", False),
    ],
)
def test_probe_uses_status_only(
    monkeypatch: pytest.MonkeyPatch, status: bytes, expected: bool
) -> None:
    monkeypatch.setattr(accounts.shutil, "which", lambda _: "/fake/codex")
    run = Mock(return_value=subprocess.CompletedProcess([], 0, b"", status))
    monkeypatch.setattr(accounts.subprocess, "run", run)
    assert accounts.probe_account() is expected
    assert run.call_args.args[0] == ["/fake/codex", "login", "status"]


def test_old_cli_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(accounts.subprocess, "run", Mock(return_value=Mock(returncode=0)))
    with pytest.raises(LLMError, match="isolated dynamic tools"):
        accounts._check_isolation("/fake/codex")


async def test_stdio_protocol_rejects_requests_during_handshake() -> None:
    reader = asyncio.StreamReader()
    reader.feed_data(b'{"id":88,"method":"execCommandApproval","params":{}}\n')
    reader.feed_data(b'{"id":1,"result":{"ready":true}}\n')
    process = Mock(stdout=reader, stdin=Mock(drain=AsyncMock()), returncode=0)
    transport = accounts._Transport(process)
    assert await transport.request("initialize", {}) == {"ready": True}
    writes = [json.loads(call.args[0]) for call in process.stdin.write.call_args_list]
    assert writes[0] == {"id": 1, "method": "initialize", "params": {}}
    assert writes[1]["id"] == 88 and "error" in writes[1]


async def test_disconnect_is_sanitized() -> None:
    reader = asyncio.StreamReader()
    reader.feed_eof()
    transport = accounts._Transport(Mock(stdout=reader))
    with pytest.raises(LLMError, match="disconnected"):
        await transport.receive()


async def test_cancellation_cancels_pending_vox2ai_approval(fake: FakeTransport) -> None:
    request = event("item/tool/call", tool="write_file", arguments={}, callId="call")
    request["id"] = 9
    fake.events = [request]
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def approval(_: Any) -> str:
        started.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()
        return "unreachable"

    task = asyncio.create_task(
        accounts.run_account(
            LLMConfig(provider="codex"),
            [],
            [{"type": "function", "function": {"name": "write_file"}}],
            approval,
            lambda _: None,
        )
    )
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled.is_set() and fake.closed
