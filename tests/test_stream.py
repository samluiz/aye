from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from openai import APIConnectionError, AuthenticationError, BadRequestError, RateLimitError

from vox2ai import llm
from vox2ai.config import LLMConfig
from vox2ai.errors import LLMError


def chunk(text=None, calls=None, index=0):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(index=index, delta=SimpleNamespace(content=text, tool_calls=calls))
        ]
    )


def call(index, identifier=None, name=None, arguments=None):
    return SimpleNamespace(
        index=index, id=identifier, function=SimpleNamespace(name=name, arguments=arguments)
    )


class FakeStream:
    def __init__(self, chunks):
        self.chunks = chunks
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        self.closed = True

    async def __aiter__(self):
        for item in self.chunks:
            if isinstance(item, BaseException):
                raise item
            yield item


@pytest.fixture
def setup(monkeypatch):
    def build(chunks):
        stream = FakeStream(chunks)
        create = AsyncMock(return_value=stream)
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.chat = SimpleNamespace(completions=SimpleNamespace(create=create))
        factory = Mock(return_value=client)
        monkeypatch.setattr(llm, "AsyncOpenAI", factory)
        config = LLMConfig(provider="ollama", model="fake-model")
        return llm.LLMClient(config), stream, client, factory

    return build


async def test_text_stream_and_config(setup):
    client, stream, transport, factory = setup(
        [chunk(), chunk(" Hello"), chunk(" world "), SimpleNamespace(choices=[])]
    )
    deltas = []
    messages = [{"role": "user", "content": "hello"}]
    result = await client.stream(messages, None, deltas.append)
    assert result == llm.LLMResponse(content="Hello world")
    assert deltas == [" Hello", " world "]
    assert isinstance(client.config, LLMConfig)
    assert client.config is client._config
    assert factory.call_args.kwargs["timeout"] == client.config.timeout_seconds
    transport.chat.completions.create.assert_awaited_once_with(
        model="fake-model", messages=messages, temperature=0.2, stream=True
    )
    assert stream.closed
    transport.__aexit__.assert_awaited_once()


async def test_interleaved_fragmented_tools(setup):
    client, _, _, _ = setup(
        [
            chunk(calls=[call(1, "call_b", "read_", '{"pa')]),
            chunk("Checking", [call(0, "call_a", "run_command", '{"command":')]),
            chunk(calls=[call(1, name="file", arguments='th":"/tmp/a"}')]),
            chunk(calls=[call(0, arguments='"pwd"}')]),
            chunk("ignored", index=1),
        ]
    )
    deltas = []
    result = await client.stream([], [{"type": "function"}], deltas.append)
    assert deltas == ["Checking"]
    assert result.tool_calls == [
        llm.ToolCall("call_a", "run_command", {"command": "pwd"}),
        llm.ToolCall("call_b", "read_file", {"path": "/tmp/a"}),
    ]


def api_error(cls, message, status):
    return cls(
        message,
        response=httpx.Response(status, request=httpx.Request("POST", "http://local.test")),
        body=None,
    )


async def test_unsupported_tools_retry(setup):
    client, stream, transport, _ = setup([chunk("fallback")])
    create = transport.chat.completions.create
    create.side_effect = [api_error(BadRequestError, "tools not supported", 400), stream]
    deltas = []
    result = await client.stream([], [{"type": "function"}], deltas.append)
    assert result.content == "fallback"
    assert deltas == ["fallback"]
    assert create.await_args_list[0].kwargs["tool_choice"] == "auto"
    assert "tools" not in create.await_args_list[1].kwargs
    assert "tool_choice" not in create.await_args_list[1].kwargs
    assert create.await_args_list[1].kwargs["stream"] is True


@pytest.mark.parametrize(
    "error,match",
    [
        (api_error(AuthenticationError, "invalid key", 401), "Authentication failed"),
        (api_error(RateLimitError, "slow down", 429), "Rate limited"),
        (api_error(BadRequestError, "invalid model", 400), "API error"),
        (
            APIConnectionError(request=httpx.Request("POST", "http://local.test")),
            "Could not connect",
        ),
    ],
)
async def test_request_errors_close_client(setup, error, match):
    client, _, transport, _ = setup([])
    transport.chat.completions.create.side_effect = error
    with pytest.raises(LLMError, match=match):
        await client.stream([], [{"type": "function"}], lambda _text: None)
    assert transport.chat.completions.create.await_count == 1
    transport.__aexit__.assert_awaited_once()


async def test_partial_response_error_does_not_retry(setup):
    client, stream, transport, _ = setup(
        [chunk("Partial"), api_error(BadRequestError, "tool stream failed", 400)]
    )
    deltas = []
    with pytest.raises(LLMError, match="API error"):
        await client.stream([], [{"type": "function"}], deltas.append)
    assert deltas == ["Partial"]
    assert transport.chat.completions.create.await_count == 1
    assert stream.closed


@pytest.mark.parametrize(
    "chunks,match",
    [([], "no choices"), ([chunk()], "empty response"), ([chunk(calls=[call(0)])], "incomplete")],
)
async def test_empty_and_incomplete_responses(setup, chunks, match):
    client, stream, _, _ = setup(chunks)
    with pytest.raises(LLMError, match=match):
        await client.stream([], None, lambda _text: None)
    assert stream.closed


@pytest.mark.parametrize("during_request", [True, False])
async def test_cancellation_closes_resources(setup, during_request):
    client, _, transport, _ = setup([])
    waiting = asyncio.Event()

    class WaitingStream(FakeStream):
        async def __aiter__(self):
            yield chunk("First")
            waiting.set()
            await asyncio.Event().wait()

    stream = WaitingStream([])

    async def create(**_kwargs):
        waiting.set()
        await asyncio.Event().wait()

    if during_request:
        transport.chat.completions.create.side_effect = create
    else:
        transport.chat.completions.create.return_value = stream
    task = asyncio.create_task(client.stream([], None, lambda _text: None))
    await asyncio.wait_for(waiting.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 1)
    transport.__aexit__.assert_awaited_once()
    if not during_request:
        assert stream.closed


async def test_callback_exception_closes_stream(setup):
    client, stream, transport, _ = setup([chunk("Hello")])

    def broken(_text):
        raise ValueError("callback failed")

    with pytest.raises(ValueError, match="callback failed"):
        await client.stream([], None, broken)
    assert stream.closed
    transport.__aexit__.assert_awaited_once()


def test_existing_chat_interface_unchanged(monkeypatch):
    transport = Mock()
    transport.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=" hello ", tool_calls=[]))]
    )
    monkeypatch.setattr(llm, "OpenAI", Mock(return_value=transport))
    client = llm.LLMClient(LLMConfig(provider="ollama"))
    assert client.chat([]) == llm.LLMResponse(content="hello")
    assert "stream" not in transport.chat.completions.create.call_args.kwargs
