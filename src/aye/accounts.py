"""Signed-in ChatGPT through Codex's local stdio app-server.

Credentials stay inside Codex. Only isolated dynamic-tool sessions are supported;
older CLIs fail closed rather than falling back to Codex's native execution tools.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from aye.config import LLMConfig
from aye.errors import LLMError
from aye.i18n import T
from aye.llm import HARD_TOOL_LIMIT, TOOL_LIMIT_MESSAGE, ToolCall


def probe_account() -> bool:
    """Read CLI login status locally, without reading or refreshing credentials."""
    executable = shutil.which("codex")
    if not executable:
        return False
    try:
        result = subprocess.run(
            [executable, "login", "status"], capture_output=True, timeout=3, check=False
        )
        status = (result.stdout + result.stderr).decode(errors="replace").lower()
        return result.returncode == 0 and "logged in using chatgpt" in status
    except (OSError, subprocess.TimeoutExpired):
        return False


def _check_isolation(executable: str) -> None:
    """Verify the installed protocol offline; unknown fields can otherwise be ignored."""
    with tempfile.TemporaryDirectory(prefix="aye-schema-") as directory:
        try:
            result = subprocess.run(
                [
                    executable,
                    "app-server",
                    "generate-json-schema",
                    "--experimental",
                    "--out",
                    directory,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=8,
                check=False,
            )
            schema = json.loads((Path(directory) / "v2/ThreadStartParams.json").read_text())
            fields = schema["properties"]
            if result.returncode or not {"isolatedDynamicTools", "dynamicTools"} <= fields.keys():
                raise ValueError("unsupported")
        except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
            raise LLMError(
                "Codex must support isolated dynamic tools; update the Codex CLI."
            ) from exc


def test_account_connection() -> tuple[bool, str]:
    """Offline access check, not a cloud entitlement or inference test."""
    if not probe_account():
        return False, T("Sign in to ChatGPT with the Codex app or CLI first.")
    executable = shutil.which("codex")
    assert executable is not None
    try:
        _check_isolation(executable)
    except LLMError as exc:
        return False, str(exc)
    return True, T(
        "ChatGPT sign-in and isolated tools available locally (cloud access not tested)."
    )


class _Transport:
    def __init__(self, process: asyncio.subprocess.Process) -> None:
        self.process = process
        self.sequence = 0

    async def send(self, message: dict[str, Any]) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(json.dumps(message).encode() + b"\n")
        await self.process.stdin.drain()

    async def receive(self) -> dict[str, Any]:
        assert self.process.stdout is not None
        line = await self.process.stdout.readline()
        if not line:
            raise LLMError("Codex app-server disconnected.")
        value: Any = json.loads(line)
        if not isinstance(value, dict):
            raise LLMError("Invalid Codex app-server response.")
        return value

    async def reject(self, message: dict[str, Any]) -> None:
        await self.send(
            {
                "id": message["id"],
                "error": {
                    "code": -32601,
                    "message": "Only Aye dynamic tool calls are permitted.",
                },
            }
        )

    async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.sequence += 1
        request_id = self.sequence
        await self.send({"id": request_id, "method": method, "params": params})
        while True:
            message = await self.receive()
            if "method" in message:
                if "id" in message:
                    await self.reject(message)
                continue
            if message.get("id") != request_id:
                continue
            if "error" in message:
                raise LLMError("Codex app-server rejected the request.")
            result = message.get("result")
            if not isinstance(result, dict):
                raise LLMError("Invalid Codex app-server result.")
            return result

    async def close(self) -> None:
        if self.process.returncode is None:
            try:
                self.process.terminate()
            except ProcessLookupError:
                return
            try:
                await asyncio.wait_for(self.process.wait(), 2)
            except TimeoutError:
                self.process.kill()
                await self.process.communicate()


async def _open_transport(executable: str, cwd: str) -> _Transport:
    process = await asyncio.create_subprocess_exec(
        executable,
        "app-server",
        "--listen",
        "stdio://",
        "--forced-login-method",
        "chatgpt",
        cwd=cwd,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        limit=16 * 1024 * 1024,
    )
    return _Transport(process)


def _inputs(messages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    instructions: list[str] = []
    inputs: list[dict[str, Any]] = []
    for message in messages:
        role = message.get("role", "user")
        content = message.get("content") or ""
        if role in ("system", "developer") and isinstance(content, str):
            instructions.append(content)
            continue
        inputs.append({"type": "text", "text": f"[{role}]"})
        if isinstance(content, str):
            inputs.append({"type": "text", "text": content})
        elif isinstance(content, list):
            for part in content:
                if part.get("type") == "text":
                    inputs.append({"type": "text", "text": part["text"]})
                elif part.get("type") == "image_url":
                    inputs.append({"type": "image", "url": part["image_url"]["url"]})
        if message.get("tool_calls"):
            inputs.append({"type": "text", "text": json.dumps(message["tool_calls"])})
        if message.get("tool_call_id"):
            inputs.append({"type": "text", "text": f"tool_call_id: {message['tool_call_id']}"})
    return "\n\n".join(instructions), inputs


async def _initialize(transport: _Transport) -> None:
    await transport.request(
        "initialize",
        {
            "clientInfo": {"name": "aye", "version": "1.0"},
            "capabilities": {"experimentalApi": True},
        },
    )
    await transport.send({"method": "initialized", "params": {}})


async def list_account_models() -> list[dict[str, str]]:
    """List the models Codex offers this account, without starting a turn."""
    executable = shutil.which("codex")
    if not executable:
        raise LLMError("Install the Codex CLI and run `codex login`.")
    transport: _Transport | None = None
    with tempfile.TemporaryDirectory(prefix="aye-account-") as cwd:
        try:
            async with asyncio.timeout(15):
                transport = await _open_transport(executable, cwd)
                await _initialize(transport)
                result = await transport.request("model/list", {})
                return [
                    {"id": item["model"], "label": item.get("displayName") or item["model"]}
                    for item in result["data"]
                    if not item.get("hidden")
                ]
        except (LLMError, OSError, ValueError, KeyError, TypeError, AttributeError, TimeoutError):
            raise LLMError("Could not load models. Run `codex login`.") from None
        finally:
            if transport is not None:
                await transport.close()


async def _run(
    transport: _Transport,
    config: LLMConfig,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    call_tool: Callable[[ToolCall], Awaitable[str]],
    on_delta: Callable[[str], None],
    cwd: str,
) -> str:
    await _initialize(transport)
    account = await transport.request("account/read", {"refreshToken": False})
    if (account.get("account") or {}).get("type") != "chatgpt":
        raise LLMError("Sign in to ChatGPT with the Codex app or CLI first.")
    dynamic_tools = [
        {
            "type": "function",
            "name": tool["function"]["name"],
            "description": tool["function"].get("description", ""),
            "inputSchema": tool["function"].get("parameters", {"type": "object"}),
        }
        for tool in tools
    ]
    names = {tool["name"] for tool in dynamic_tools}
    instructions, inputs = _inputs(messages)
    thread = await transport.request(
        "thread/start",
        {
            "model": config.model if config.model not in ("", "gpt-4.1-mini") else None,
            "modelProvider": "openai",
            "ephemeral": True,
            "isolatedDynamicTools": True,
            "dynamicTools": dynamic_tools,
            "sandbox": "read-only",
            "approvalPolicy": "untrusted",
            "approvalsReviewer": "user",
            "environments": [],
            "cwd": cwd,
            "baseInstructions": instructions,
            "developerInstructions": "Use only the provided Aye tools. Respect user denials.",
        },
    )
    thread_id = thread["thread"]["id"]
    # Read the turn response in the event loop: tool requests/deltas can arrive first.
    await transport.send(
        {
            "id": "turn",
            "method": "turn/start",
            "params": {
                "threadId": thread_id,
                "input": inputs,
            },
        }
    )
    chunks: list[str] = []
    completed_text: list[str] = []
    remaining_tools = HARD_TOOL_LIMIT
    while True:
        message = await transport.receive()
        method = message.get("method")
        params = message.get("params", {})
        if "id" in message and method:
            if (
                method != "item/tool/call"
                or params.get("tool") not in names
                or params.get("threadId") != thread_id
                or params.get("namespace")
                or not isinstance(params.get("arguments"), dict)
            ):
                await transport.reject(message)
                continue
            if not remaining_tools:
                raise LLMError(TOOL_LIMIT_MESSAGE)
            remaining_tools -= 1
            try:
                result = await call_tool(
                    ToolCall(
                        id=params["callId"], name=params["tool"], arguments=params["arguments"]
                    )
                )
                item = (
                    {"type": "inputImage", "imageUrl": result}
                    if result.startswith("data:image/png;base64,")
                    else {"type": "inputText", "text": result}
                )
                response: dict[str, Any] = {"success": True, "contentItems": [item]}
            except Exception:
                response = {
                    "success": False,
                    "contentItems": [{"type": "inputText", "text": "Aye tool failed."}],
                }
            await transport.send({"id": message["id"], "result": response})
        elif "error" in message or method == "error":
            raise LLMError("Codex account request failed.")
        elif params.get("threadId") == thread_id:
            if method == "item/agentMessage/delta":
                delta = params.get("delta", "")
                chunks.append(delta)
                on_delta(delta)
            elif (
                method == "item/completed" and params.get("item", {}).get("type") == "agentMessage"
            ):
                completed_text.append(params["item"].get("text", ""))
            elif method == "turn/completed":
                if params.get("turn", {}).get("status") != "completed":
                    raise LLMError("Codex account turn did not complete.")
                return "".join(chunks) or "\n".join(completed_text)


async def run_account(
    config: LLMConfig,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    call_tool: Callable[[ToolCall], Awaitable[str]],
    on_delta: Callable[[str], None],
) -> str:
    """Run one bounded turn; cancellation terminates the owned server and pending tools."""
    if config.provider != "codex":
        raise LLMError("Unsupported signed-in account provider.")
    executable = shutil.which("codex")
    if not executable:
        raise LLMError("Install the Codex CLI and sign in to ChatGPT first.")
    transport: _Transport | None = None
    with tempfile.TemporaryDirectory(prefix="aye-account-") as cwd:
        try:
            async with asyncio.timeout(config.timeout_seconds) as deadline:

                async def approved_tool(call: ToolCall) -> str:
                    # Human review and portal consent have their own time budgets.
                    deadline.reschedule(None)
                    try:
                        return await call_tool(call)
                    finally:
                        deadline.reschedule(
                            asyncio.get_running_loop().time() + config.timeout_seconds
                        )

                await asyncio.to_thread(_check_isolation, executable)
                transport = await _open_transport(executable, cwd)
                return await _run(transport, config, messages, tools, approved_tool, on_delta, cwd)
        except TimeoutError:
            raise LLMError("Codex account request timed out.") from None
        except (OSError, ValueError, KeyError, TypeError):
            raise LLMError("Codex app-server protocol failed.") from None
        finally:
            if transport is not None:
                await transport.close()
