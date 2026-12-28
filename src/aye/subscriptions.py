"""Turns through installed, signed-in provider CLIs.

Claude Code can call Aye's own tools. Antigravity and OpenCode are text only.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from aye.config import LLMConfig
from aye.errors import LLMError
from aye.i18n import T
from aye.llm import HARD_TOOL_LIMIT, TOOL_LIMIT_MESSAGE, ToolCall

_CLI = {"gemini": "agy", "claude": "claude", "opencode": "opencode"}
_GO_PREFIX = "opencode-go/"
_DEFAULT_GO_MODEL = "kimi-k3"
_LOGIN_HINT = {
    "gemini": T("Sign in with `agy login`."),
    "claude": T("Sign in to a Claude subscription with `claude auth login`."),
    "opencode": T("Connect your OpenCode Go subscription in OpenCode with `/connect`."),
}


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _environment(provider: str, cwd: str) -> dict[str, str]:
    # Keep the CLI's usual account store and desktop keyring access, while
    # excluding inherited API keys, endpoint overrides, and tool configuration.
    names = (
        "HOME",
        "USER",
        "LOGNAME",
        "PATH",
        "LANG",
        "LC_ALL",
        "XDG_RUNTIME_DIR",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_STATE_HOME",
        "XDG_CACHE_HOME",
        "DBUS_SESSION_BUS_ADDRESS",
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "NO_PROXY",
        "https_proxy",
        "http_proxy",
        "no_proxy",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
    )
    env = {name: os.environ[name] for name in names if name in os.environ}
    if provider == "opencode":
        deny = json.dumps({"*": "deny"})
        env.update(
            XDG_CONFIG_HOME=cwd,
            OPENCODE_CONFIG_DIR=cwd,
            OPENCODE_DISABLE_PROJECT_CONFIG="true",
            OPENCODE_DISABLE_EXTERNAL_SKILLS="true",
            OPENCODE_DISABLE_CLAUDE_CODE="true",
            OPENCODE_DISABLE_AUTOUPDATE="true",
            OPENCODE_DISABLE_AUTOCOMPACT="true",
            OPENCODE_PERMISSION=deny,
            OPENCODE_CONFIG_CONTENT=json.dumps(
                {
                    "permission": {"*": "deny"},
                    "share": "disabled",
                    "enabled_providers": ["opencode-go"],
                }
            ),
        )
    elif provider == "gemini":
        env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
    else:
        env["DISABLE_AUTOUPDATER"] = "1"
        # Approvals wait for the user, so a tool call can take minutes.
        env["MCP_TOOL_TIMEOUT"] = "3600000"
    return env


def _gemini_command(executable: str, cwd: str) -> list[str]:
    bubblewrap = shutil.which("bwrap")
    if not bubblewrap:
        raise LLMError("Install Bubblewrap to isolate Antigravity chat from local customizations.")
    home = Path.home()
    profile = home / ".gemini"
    command = [
        bubblewrap,
        "--die-with-parent",
        "--unshare-pid",
        "--ro-bind",
        "/",
        "/",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--bind",
        cwd,
        cwd,
        "--setenv",
        "TMPDIR",
        cwd,
        "--setenv",
        "XDG_CACHE_HOME",
        cwd,
    ]
    # Antigravity owns its account state. Let the CLI access it through a
    # private copy-on-write mount, with customization directories overmounted.
    if profile.is_dir():
        command.extend(["--overlay-src", str(profile), "--tmp-overlay", str(profile)])
    else:
        command.extend(["--tmpfs", str(profile)])
    for directory in (
        profile / "config",
        profile / "antigravity-cli",
        profile / "skills",
        profile / "extensions",
        home / ".agents",
    ):
        command.extend(["--tmpfs", str(directory)])
    legacy_rules = profile / "GEMINI.md"
    if legacy_rules.exists() or legacy_rules.is_symlink():
        command.extend(["--ro-bind", "/dev/null", str(legacy_rules)])
    return [*command, "--chdir", cwd, "--", executable]


def _probe(provider: str, executable: str, cwd: str, env: dict[str, str]) -> tuple[bool, str]:
    args = {
        "gemini": ["login", "--status"],
        "claude": ["auth", "status"],
        "opencode": ["--pure", "models", "opencode-go"],
    }[provider]
    try:
        command = _gemini_command(executable, cwd) if provider == "gemini" else [executable]
        if provider == "opencode":
            _check_opencode(executable, cwd, env)
        result = subprocess.run(
            [*command, *args],
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE if provider == "gemini" else subprocess.DEVNULL,
            timeout=12,
            check=False,
        )
        ready = result.returncode == 0
        if provider == "gemini" and not ready and result.stderr.startswith(b"bwrap:"):
            return False, T("Bubblewrap could not isolate the Antigravity CLI.")
        if ready and provider == "claude":
            ready = _object(json.loads(result.stdout)).get("authMethod") == "claude.ai"
        elif ready and provider == "opencode":
            ready = any(line.startswith(_GO_PREFIX.encode()) for line in result.stdout.splitlines())
    except LLMError as exc:
        return False, str(exc)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False, T(
            "Could not check {provider} through its CLI. {hint}",
            provider=provider,
            hint=_LOGIN_HINT[provider],
        )
    if not ready:
        return False, _LOGIN_HINT[provider]
    if provider == "opencode":
        return True, T("OpenCode Go models are visible. Cloud access and billing were not checked.")
    return True, T(
        "{provider} CLI sign-in detected. Cloud access and billing were not checked.",
        provider=provider,
    )


def _check_opencode(executable: str, cwd: str, env: dict[str, str]) -> None:
    # OpenCode 2 uses a different permission schema. The deny policy below
    # targets the installed OpenCode 1 protocol.
    version = subprocess.run(
        [executable, "--version"],
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=5,
        check=False,
    )
    match = re.fullmatch(rb"1\.(\d+)\.(\d+)", version.stdout.strip())
    if version.returncode or not match or tuple(map(int, match.groups())) < (17, 15):
        raise LLMError("OpenCode Go chat requires OpenCode 1.x, version 1.17.15 or later.")
    if any(Path("/etc/opencode", name).exists() for name in ("opencode.json", "opencode.jsonc")):
        raise LLMError("OpenCode Go chat cannot verify tool isolation with system configuration.")


def check_subscription(provider: str) -> tuple[bool, str]:
    """Check CLI readiness without sending a chat prompt or exposing diagnostics."""
    if provider not in _CLI:
        return False, T("Unsupported subscription provider.")
    executable = shutil.which(_CLI[provider])
    if not executable:
        return False, T(
            "Install the `{cli}` CLI. {hint}", cli=_CLI[provider], hint=_LOGIN_HINT[provider]
        )
    with tempfile.TemporaryDirectory(prefix="aye-subscription-") as cwd:
        return _probe(provider, executable, cwd, _environment(provider, cwd))


def list_subscription_models(provider: str) -> list[dict[str, str]]:
    """List models through the provider CLI without sending a chat prompt."""
    if provider == "claude":
        # Claude Code has no list command. Its aliases always follow the latest release.
        return [
            {"id": name, "label": f"{name.title()} (latest)"}
            for name in ("sonnet", "opus", "haiku", "fable")
        ]
    executable = shutil.which(_CLI[provider])
    if not executable:
        raise LLMError(
            "Install the `{cli}` CLI. {hint}", cli=_CLI[provider], hint=_LOGIN_HINT[provider]
        )
    failure = T("Could not load models. {hint}", hint=_LOGIN_HINT[provider])
    with tempfile.TemporaryDirectory(prefix="aye-subscription-") as cwd:
        command = (
            [*_gemini_command(executable, cwd), "models"]
            if provider == "gemini"
            else [executable, "--pure", "models", "opencode-go"]
        )
        try:
            result = subprocess.run(
                command,
                cwd=cwd,
                env=_environment(provider, cwd),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=20,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise LLMError(failure) from None
    models = []
    for line in result.stdout.decode(errors="replace").splitlines():
        model, _, label = line.strip().partition("\t")
        if provider == "opencode":
            if not model.startswith(_GO_PREFIX):
                continue
            model = model.removeprefix(_GO_PREFIX)
        elif not label:
            continue
        models.append({"id": model, "label": label.strip() or model})
    if result.returncode or not models:
        raise LLMError(failure)
    return models


def _prompt(messages: list[dict[str, Any]]) -> str:
    transcript = []
    for message in messages:
        role, content = message.get("role"), message.get("content")
        if role not in ("system", "developer", "user", "assistant") or message.get("tool_calls"):
            raise LLMError("Subscription chat accepts text messages without tool calls.")
        if isinstance(content, list) and all(
            _object(part).get("type") == "text" and isinstance(part.get("text"), str)
            for part in content
        ):
            content = "\n".join(part["text"] for part in content)
        if not isinstance(content, str):
            raise LLMError("Subscription chat accepts text content only.")
        transcript.append({"role": role, "content": content})
    if not transcript or transcript[-1]["role"] != "user":
        raise LLMError("Subscription chat requires a user message at the end of the conversation.")
    return (
        "Respond to the final user message in the conversation below. Reply in text only. "
        "No tools are available.\n\n" + json.dumps(transcript, ensure_ascii=False)
    )


def _request(provider: str, model: str, prompt: str) -> tuple[list[str], bytes]:
    if model and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/#-]*", model):
        raise LLMError("Invalid subscription model ID.")
    if provider == "opencode":
        model = model.removeprefix(_GO_PREFIX) or _DEFAULT_GO_MODEL
        if "/" in model:
            raise LLMError("Select a model from OpenCode Go (opencode-go/<model>).")
        return [
            "--pure",
            "run",
            "--format",
            "json",
            "--title",
            "Aye chat",
            "--model",
            _GO_PREFIX + model,
        ], prompt.encode()
    settings = {
        "toolPermission": "strict",
        "modelProvider": "",
        "useG1Credits": False,
        "allowNonWorkspaceAccess": False,
        "permissions": {
            "allow": [],
            "ask": [],
            "deny": [
                f"{action}(*)"
                for action in (
                    "command",
                    "unsandboxed",
                    "read_file",
                    "write_file",
                    "read_url",
                    "execute_url",
                    "download_url",
                    "mcp",
                )
            ],
        },
    }
    args = [
        "--no-server",
        "--mode",
        "plan",
        "--disable-slash-commands",
        "--settings",
        json.dumps(settings),
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--model",
        model or "gemini-helium-low",
    ]
    line = json.dumps({"event": "user", "message": {"content": prompt}})
    return args, (line + "\n").encode()


async def _read_turn(
    provider: str, stream: asyncio.StreamReader, on_delta: Callable[[str], None]
) -> str:
    chunks: list[str] = []
    completed = False
    async for line in stream:
        if not line.strip():
            continue
        event = _object(json.loads(line))
        kind = event.get("type")
        delta = None
        if provider == "gemini":
            if event.get("event") == "step_update":
                step = _object(event.get("step_update"))
                if step.get("step_type") == "agent_response":
                    delta = step.get("text_delta")
                elif step.get("step_type") == "tool":
                    raise LLMError("Gemini attempted a native tool call in chat mode.")
            elif event.get("event") == "result":
                result = _object(event.get("result"))
                if result.get("status") != "SUCCESS":
                    raise LLMError("Gemini CLI did not complete the chat turn.")
                completed = True
                if not chunks:
                    delta = result.get("response")
        else:
            if kind == "tool_use":
                raise LLMError("OpenCode attempted a native tool call in chat mode.")
            if kind == "error":
                error = _object(event.get("error"))
                data = _object(error.get("data"))
                if error.get("name") == "ProviderAuthError" or data.get("statusCode") == 401:
                    raise LLMError(
                        "OpenCode Go rejected the saved API key. If it expired, create a new one "
                        "in OpenCode Console, then add it in OpenCode with `/connect`."
                    )
                raise LLMError(
                    "OpenCode Go did not complete the chat turn. Check sign-in, model access, "
                    "and Go quota in OpenCode."
                )
            if kind == "text":
                delta = _object(event.get("part")).get("text")
            if kind == "step_finish":
                completed = True
        if isinstance(delta, str) and delta:
            chunks.append(delta)
            on_delta(delta)
    if not completed or not "".join(chunks).strip():
        raise LLMError("{provider} CLI returned no complete text reply.", provider=provider)
    return "".join(chunks)


async def _send(writer: asyncio.StreamWriter, data: bytes) -> None:
    try:
        writer.write(data)
        await writer.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass
    finally:
        writer.close()


async def run_subscription(
    config: LLMConfig, messages: list[dict[str, Any]], on_delta: Callable[[str], None]
) -> str:
    """Run one bounded text turn with no native tool execution path."""
    provider = str(config.provider)
    if provider not in ("gemini", "opencode"):
        raise LLMError("Unsupported subscription provider.")
    executable = shutil.which(_CLI[provider])
    if not executable:
        raise LLMError(
            "Install the `{cli}` CLI. {hint}", cli=_CLI[provider], hint=_LOGIN_HINT[provider]
        )
    args, data = _request(provider, config.model, _prompt(messages))
    process = None
    with tempfile.TemporaryDirectory(prefix="aye-subscription-") as cwd:
        env = _environment(provider, cwd)
        try:
            async with asyncio.timeout(config.timeout_seconds):
                if provider == "opencode":
                    await asyncio.to_thread(_check_opencode, executable, cwd, env)
                else:
                    ready, message = await asyncio.to_thread(_probe, provider, executable, cwd, env)
                    if not ready:
                        raise LLMError(message)
                command = _gemini_command(executable, cwd) if provider == "gemini" else [executable]
                process = await asyncio.create_subprocess_exec(
                    *command,
                    *args,
                    cwd=cwd,
                    env=env,
                    start_new_session=True,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                    limit=2**22,
                )
                assert process.stdin is not None and process.stdout is not None
                writer = asyncio.create_task(_send(process.stdin, data))
                try:
                    reply = await _read_turn(provider, process.stdout, on_delta)
                    await writer
                    if await process.wait():
                        raise LLMError(
                            "{provider} CLI exited unsuccessfully. {hint}",
                            provider=provider,
                            hint=_LOGIN_HINT[provider],
                        )
                    return reply
                finally:
                    writer.cancel()
                    await asyncio.gather(writer, return_exceptions=True)
        except TimeoutError:
            raise LLMError(
                "{provider} subscription request timed out.", provider=provider
            ) from None
        except (OSError, ValueError, subprocess.TimeoutExpired):
            raise LLMError(
                "{provider} CLI failed to exchange chat messages.", provider=provider
            ) from None
        finally:
            if process is not None and process.returncode is None:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                await process.communicate()


_MCP_PREFIX = "mcp__aye__"


def _claude_content(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Flatten the conversation into one user message, keeping attached images."""
    text: list[str] = []
    images: list[dict[str, Any]] = []
    for message in messages:
        content = message.get("content") or ""
        parts: list[dict[str, Any]] = (
            content if isinstance(content, list) else [{"type": "text", "text": content}]
        )
        for part in parts:
            if part.get("type") == "text":
                text.append(
                    f"[{message['role']}]\n{part['text']}" if messages[1:] else part["text"]
                )
            elif part.get("type") == "image_url":
                header, _, data = part["image_url"]["url"].partition(";base64,")
                media_type = header.removeprefix("data:")
                source = {"type": "base64", "media_type": media_type, "data": data}
                images.append({"type": "image", "source": source})
    return [*images, {"type": "text", "text": "\n\n".join(text)}]


def _tool_result(output: str) -> dict[str, Any]:
    header, separator, data = output.partition(";base64,")
    if separator and header.startswith("data:image/"):
        media_type = header.removeprefix("data:")
        return {"content": [{"type": "image", "data": data, "mimeType": media_type}]}
    return {"content": [{"type": "text", "text": output}]}


async def _claude_turn(
    process: asyncio.subprocess.Process,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    call_tool: Callable[[ToolCall], Awaitable[str]],
    on_delta: Callable[[str], None],
) -> str:
    """Exchange one turn, serving Aye's tools over the CLI's in-process MCP channel."""
    assert process.stdin is not None and process.stdout is not None
    stdin = process.stdin

    async def send(payload: dict[str, Any]) -> None:
        stdin.write(json.dumps(payload).encode() + b"\n")
        await stdin.drain()

    functions = [tool["function"] for tool in tools]
    names = {function["name"] for function in functions}
    calls = 0

    async def answer(rpc: dict[str, Any]) -> dict[str, Any]:
        nonlocal calls
        method, params = rpc.get("method"), _object(rpc.get("params"))
        if method == "initialize":
            return {
                "protocolVersion": params.get("protocolVersion"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "aye", "version": "1"},
            }
        if method == "tools/list":
            return {
                "tools": [
                    {
                        "name": function["name"],
                        "description": function.get("description", ""),
                        "inputSchema": function.get("parameters", {"type": "object"}),
                    }
                    for function in functions
                ]
            }
        if method != "tools/call":
            return {}
        if params.get("name") not in names:
            return {**_tool_result("Unknown tool."), "isError": True}
        calls += 1
        if calls > HARD_TOOL_LIMIT:
            raise LLMError(TOOL_LIMIT_MESSAGE)
        call = ToolCall(
            id=str(rpc.get("id")),
            name=params["name"],
            arguments=_object(params.get("arguments")),
        )
        try:
            return _tool_result(await call_tool(call))
        except Exception:
            return {**_tool_result("Aye tool failed."), "isError": True}

    await send(
        {
            "type": "control_request",
            "request_id": "initialize",
            "request": {"subtype": "initialize", "hooks": None},
        }
    )
    await send(
        {
            "type": "user",
            "message": {"role": "user", "content": _claude_content(messages)},
            "parent_tool_use_id": None,
            "session_id": "default",
        }
    )
    chunks: list[str] = []
    new_paragraph = False
    async for line in process.stdout:
        if not line.strip():
            continue
        event = _object(json.loads(line))
        kind = event.get("type")
        if kind == "control_request":
            request = _object(event.get("request"))
            reply: dict[str, Any] = {"request_id": event.get("request_id")}
            if request.get("subtype") == "mcp_message":
                rpc = _object(request.get("message"))
                result = {"jsonrpc": "2.0", "id": rpc.get("id"), "result": await answer(rpc)}
                reply.update(subtype="success", response={"mcp_response": result})
                new_paragraph = bool(chunks)
            else:
                reply.update(subtype="error", error="Not supported by Aye.")
            await send({"type": "control_response", "response": reply})
        elif kind == "stream_event":
            update = _object(event.get("event"))
            block = _object(update.get("content_block"))
            if block.get("type") == "tool_use" and not str(block.get("name")).startswith(
                _MCP_PREFIX
            ):
                raise LLMError("Claude attempted a tool Aye does not provide.")
            part = _object(update.get("delta"))
            if part.get("type") == "text_delta" and part.get("text"):
                delta = ("\n\n" if new_paragraph else "") + str(part["text"])
                new_paragraph = False
                chunks.append(delta)
                on_delta(delta)
        elif kind == "result":
            if event.get("is_error") or event.get("subtype") != "success":
                raise LLMError(
                    "Claude did not complete the reply. Check your sign-in and usage limits "
                    "in Claude Code."
                )
            return "".join(chunks) or str(event.get("result") or "")
    raise LLMError("Claude CLI closed before replying.")


@dataclass
class _ClaudeProcess:
    args: list[str]
    process: asyncio.subprocess.Process
    directory: tempfile.TemporaryDirectory[str]

    async def close(self) -> None:
        if self.process.returncode is None:
            with suppress(ProcessLookupError):
                os.killpg(self.process.pid, signal.SIGKILL)
            await self.process.communicate()
        self.directory.cleanup()


_standby: _ClaudeProcess | None = None


def _claude_args(config: LLMConfig, system: str, tools: list[dict[str, Any]]) -> list[str]:
    executable = shutil.which("claude")
    if not executable:
        raise LLMError("Install the `claude` CLI. {hint}", hint=_LOGIN_HINT["claude"])
    if config.model and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:\[\]-]*", config.model):
        raise LLMError("Invalid Claude model ID.")
    names = [_MCP_PREFIX + tool["function"]["name"] for tool in tools]
    return [
        executable,
        "--print",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
        "--safe-mode",
        "--setting-sources",
        "",
        "--strict-mcp-config",
        "--mcp-config",
        json.dumps({"mcpServers": {"aye": {"type": "sdk", "name": "aye"}}}),
        "--tools",
        "",
        "--allowedTools",
        ",".join(names),
        "--disable-slash-commands",
        "--no-session-persistence",
        "--settings",
        '{"disableAllHooks":true}',
        "--system-prompt",
        system,
        "--model",
        config.model or "sonnet",
    ]


async def _start_claude(args: list[str]) -> _ClaudeProcess:
    directory = tempfile.TemporaryDirectory(prefix="aye-subscription-")
    try:
        env = _environment("claude", directory.name)
        ready, message = await asyncio.to_thread(_probe, "claude", args[0], directory.name, env)
        if not ready:
            raise LLMError(message)
        process = await asyncio.create_subprocess_exec(
            *args,
            cwd=directory.name,
            env=env,
            start_new_session=True,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=2**25,
        )
    except BaseException:
        directory.cleanup()
        raise
    return _ClaudeProcess(args, process, directory)


async def prewarm_claude(config: LLMConfig, system: str, tools: list[dict[str, Any]]) -> None:
    """Start the CLI while the user is still talking. Nothing is sent until run_claude."""
    global _standby
    args = _claude_args(config, system, tools)
    if _standby and _standby.args == args and _standby.process.returncode is None:
        return
    await discard_claude()
    started = await _start_claude(args)
    await discard_claude()
    _standby = started


async def discard_claude() -> None:
    """Stop a prewarmed CLI that was not used."""
    global _standby
    unused, _standby = _standby, None
    if unused is not None:
        await unused.close()


async def run_claude(
    config: LLMConfig,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    call_tool: Callable[[ToolCall], Awaitable[str]],
    on_delta: Callable[[str], None],
) -> str:
    """Run one agent turn through Claude Code with only Aye's tools available."""
    global _standby
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    args = _claude_args(config, system, tools)
    claude = None
    if _standby and _standby.args == args and _standby.process.returncode is None:
        claude, _standby = _standby, None
    try:
        async with asyncio.timeout(config.timeout_seconds) as deadline:

            async def timed_tool(call: ToolCall) -> str:
                # Human review and portal consent have their own time budgets.
                deadline.reschedule(None)
                try:
                    return await call_tool(call)
                finally:
                    deadline.reschedule(asyncio.get_running_loop().time() + config.timeout_seconds)

            if claude is None:
                claude = await _start_claude(args)
            turn = [m for m in messages if m["role"] != "system"]
            return await _claude_turn(claude.process, turn, tools, timed_tool, on_delta)
    except TimeoutError:
        raise LLMError("Claude request timed out.") from None
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        raise LLMError("Claude CLI failed to exchange messages.") from None
    finally:
        if claude is not None:
            await claude.close()
