"""OpenAI-compatible LLM client with native tool calling and vision support."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from openai import (
    APIConnectionError,
    APIError,
    AsyncOpenAI,
    AuthenticationError,
    BadRequestError,
    OpenAI,
    RateLimitError,
)

from aye.config import LLMConfig
from aye.errors import LLMError
from aye.i18n import T
from aye.providers import (
    get_template,
    resolve_api_key,
    resolve_base_url,
    resolve_model,
)

# Past this, the agent is told to stop and report. Providers stop the turn a little later.
MAX_TOOL_STEPS = 60
HARD_TOOL_LIMIT = MAX_TOOL_STEPS + 5
TOOL_LIMIT_MESSAGE = T("This took too many steps, so Aye stopped. Ask it to continue.")


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class LLMResponse:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)


def _parse_tool_arguments(raw: str | None) -> dict[str, Any]:
    if not raw or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise LLMError("Invalid tool arguments.") from exc
    if not isinstance(parsed, dict):
        raise LLMError("Expected an object for tool arguments.")
    return parsed


class LLMClient:
    """OpenAI-compatible Chat Completions client (OpenAI, OpenRouter, Ollama, LM Studio)."""

    def __init__(self, config: LLMConfig) -> None:
        self._config = config
        self._client: OpenAI | None = None

    @property
    def config(self) -> LLMConfig:
        return self._config

    def _client_options(self) -> dict[str, Any]:
        base_url = resolve_base_url(self._config)
        if not base_url:
            raise LLMError("No base URL configured for custom provider.")

        template = get_template(self._config.provider)
        api_key = resolve_api_key(self._config)
        if template.requires_api_key and not api_key:
            raise LLMError(
                "No API key configured for {provider}. "
                "Set {variable} or paste your key in Settings.",
                provider=template.display_name,
                variable=template.env_var,
            )

        return {
            "api_key": api_key or "local",
            "base_url": base_url,
            "timeout": self._config.timeout_seconds,
        }

    def _get_client(self) -> OpenAI:
        if self._client is None:
            self._client = OpenAI(**self._client_options())
        return self._client

    async def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        on_delta: Callable[[str], None],
    ) -> LLMResponse:
        """Stream text and assemble indexed tool fragments without blocking the loop.

        The callback receives raw text fragments on the calling event loop. Cancel
        the task to close the response and its per-request HTTP client. Tool-less
        retry happens only before consuming a response, so text is never replayed.
        """
        kwargs: dict[str, Any] = {
            "model": resolve_model(self._config),
            "messages": messages,
            "temperature": 0.2,
            "stream": True,
        }
        if tools:
            kwargs.update(tools=tools, tool_choice="auto")
        content: list[str] = []
        fragments: dict[int, dict[str, str]] = {}
        saw_choice = False
        try:
            async with AsyncOpenAI(**self._client_options()) as client:
                try:
                    response = await client.chat.completions.create(**kwargs)
                except BadRequestError as exc:
                    if not tools or "tool" not in str(exc).lower():
                        raise
                    kwargs.pop("tools", None)
                    kwargs.pop("tool_choice", None)
                    response = await client.chat.completions.create(**kwargs)
                async with response:
                    async for chunk in response:
                        for choice in chunk.choices:
                            if choice.index != 0:
                                continue
                            saw_choice = True
                            delta = choice.delta
                            if delta.content:
                                content.append(delta.content)
                                on_delta(delta.content)
                            for call in delta.tool_calls or []:
                                fields = fragments.setdefault(
                                    call.index, {"id": "", "name": "", "arguments": ""}
                                )
                                if call.id:
                                    fields["id"] += call.id
                                if call.function is not None:
                                    fields["name"] += call.function.name or ""
                                    fields["arguments"] += call.function.arguments or ""
        except AuthenticationError as exc:
            raise LLMError("Authentication failed — check your API key.") from exc
        except RateLimitError as exc:
            raise LLMError("Rate limited by provider — try again shortly.") from exc
        except APIConnectionError as exc:
            raise LLMError(
                "Could not connect to {url}: {error}", url=resolve_base_url(self._config), error=exc
            ) from exc
        except APIError as exc:
            raise LLMError("API error: {error}", error=exc) from exc

        if not saw_choice:
            raise LLMError("LLM returned no choices.")
        tool_calls: list[ToolCall] = []
        for index in sorted(fragments):
            fields = fragments[index]
            if not fields["id"] or not fields["name"]:
                raise LLMError("LLM returned an incomplete tool call.")
            tool_calls.append(
                ToolCall(fields["id"], fields["name"], _parse_tool_arguments(fields["arguments"]))
            )
        text = "".join(content).strip()
        if not text and not tool_calls:
            raise LLMError("LLM returned an empty response.")
        return LLMResponse(content=text, tool_calls=tool_calls)

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        """Send a multi-turn chat request with optional native tool definitions."""
        client = self._get_client()
        model = resolve_model(self._config)

        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": 0.2,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"

        try:
            response = client.chat.completions.create(**kwargs)
        except BadRequestError as exc:
            # Graceful fallback for local models that do not support tool calling.
            if tools and "tool" in str(exc).lower():
                kwargs.pop("tools", None)
                kwargs.pop("tool_choice", None)
                try:
                    response = client.chat.completions.create(**kwargs)
                except APIError as retry_exc:
                    raise LLMError("API error: {error}", error=retry_exc) from retry_exc
            else:
                raise LLMError("API error: {error}", error=exc) from exc
        except AuthenticationError as exc:
            raise LLMError("Authentication failed — check your API key.") from exc
        except RateLimitError as exc:
            raise LLMError("Rate limited by provider — try again shortly.") from exc
        except APIConnectionError as exc:
            raise LLMError(
                "Could not connect to {url}: {error}", url=resolve_base_url(self._config), error=exc
            ) from exc
        except APIError as exc:
            raise LLMError("API error: {error}", error=exc) from exc

        if not response.choices:
            raise LLMError("LLM returned no choices.")

        message = response.choices[0].message
        content = (message.content or "").strip()
        tool_calls: list[ToolCall] = []
        for tc in message.tool_calls or []:
            fn = getattr(tc, "function", None)
            if fn is None:
                continue
            tool_calls.append(
                ToolCall(
                    id=tc.id,
                    name=fn.name,
                    arguments=_parse_tool_arguments(fn.arguments),
                )
            )

        if not content and not tool_calls:
            raise LLMError("LLM returned an empty response.")

        return LLMResponse(content=content, tool_calls=tool_calls)
