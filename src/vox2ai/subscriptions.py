"""Text-only turns through installed, signed-in provider CLIs."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

from vox2ai.config import LLMConfig
from vox2ai.errors import LLMError

_CLI = {"gemini": "agy", "claude": "claude", "opencode": "opencode"}
_GO_PREFIX = "opencode-go/"
_DEFAULT_GO_MODEL = "kimi-k3"
_LOGIN_HINT = {
    "gemini": "Sign in with `agy login`.",
    "claude": "Sign in to a Claude subscription with `claude auth login`.",
    "opencode": "Connect your OpenCode Go subscription in OpenCode with `/connect`.",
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
            return False, "Bubblewrap could not isolate the Antigravity CLI."
        if ready and provider == "claude":
            ready = _object(json.loads(result.stdout)).get("authMethod") == "claude.ai"
        elif ready and provider == "opencode":
            ready = any(line.startswith(_GO_PREFIX.encode()) for line in result.stdout.splitlines())
    except LLMError as exc:
        return False, str(exc)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False, f"Could not check {provider} through its CLI. {_LOGIN_HINT[provider]}"
    if not ready:
        return False, _LOGIN_HINT[provider]
    if provider == "opencode":
        return True, "OpenCode Go models are visible. Cloud access and billing were not checked."
    return True, f"{provider} CLI sign-in detected. Cloud access and billing were not checked."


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
        return False, "Unsupported subscription provider."
    executable = shutil.which(_CLI[provider])
    if not executable:
        return False, f"Install the `{_CLI[provider]}` CLI. {_LOGIN_HINT[provider]}"
    with tempfile.TemporaryDirectory(prefix="vox2ai-subscription-") as cwd:
        return _probe(provider, executable, cwd, _environment(provider, cwd))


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
            "Vox2ai chat",
            "--model",
            _GO_PREFIX + model,
        ], prompt.encode()
    if provider == "claude":
        return [
            "--print",
            "--output-format",
            "stream-json",
            "--verbose",
            "--include-partial-messages",
            "--safe-mode",
            "--setting-sources",
            "",
            "--strict-mcp-config",
            "--mcp-config",
            "{}",
            "--disallowedTools",
            "mcp__*",
            "--tools",
            "",
            "--disable-slash-commands",
            "--no-session-persistence",
            "--settings",
            '{"disableAllHooks":true}',
            "--model",
            model or "sonnet",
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
        elif provider == "claude":
            if kind == "stream_event":
                update = _object(event.get("event"))
                if _object(update.get("content_block")).get("type") == "tool_use":
                    raise LLMError("Claude attempted a native tool call in chat mode.")
                part = _object(update.get("delta"))
                if part.get("type") == "text_delta":
                    delta = part.get("text")
            elif kind == "result":
                if event.get("is_error") or event.get("subtype") != "success":
                    raise LLMError("Claude CLI did not complete the chat turn.")
                completed = True
                if not chunks:
                    delta = event.get("result")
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
        raise LLMError(f"{provider} CLI returned no complete text reply.")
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
    if provider not in _CLI:
        raise LLMError("Unsupported subscription provider.")
    executable = shutil.which(_CLI[provider])
    if not executable:
        raise LLMError(f"Install the `{_CLI[provider]}` CLI. {_LOGIN_HINT[provider]}")
    args, data = _request(provider, config.model, _prompt(messages))
    process = None
    with tempfile.TemporaryDirectory(prefix="vox2ai-subscription-") as cwd:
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
                            f"{provider} CLI exited unsuccessfully. {_LOGIN_HINT[provider]}"
                        )
                    return reply
                finally:
                    writer.cancel()
                    await asyncio.gather(writer, return_exceptions=True)
        except TimeoutError:
            raise LLMError(f"{provider} subscription request timed out.") from None
        except (OSError, ValueError, subprocess.TimeoutExpired):
            raise LLMError(f"{provider} CLI failed to exchange chat messages.") from None
        finally:
            if process is not None and process.returncode is None:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                await process.communicate()
