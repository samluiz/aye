"""Shell command tool routed through aye.commands safety checks."""

from __future__ import annotations

import os
import signal
import subprocess
import threading
from pathlib import Path
from typing import Any

from platformdirs import user_state_path

from aye.agent.tools_base import RiskLevel, Tool, ToolResult
from aye.commands import is_blocked, run_command
from aye.config import SafetyConfig
from aye.errors import CommandExecutionError
from aye.i18n import T
from aye.reminders import notify

_BACKGROUND_SECONDS = 3600


def _run_in_background(command: str, purpose: str, cwd: Path) -> ToolResult:
    """Start *command* and notify the user when it ends."""
    folder = user_state_path("aye")
    folder.mkdir(parents=True, exist_ok=True)
    log = folder / "last-background-command.log"
    try:
        with log.open("wb") as output:
            log.chmod(0o600)
            process = subprocess.Popen(
                command,
                shell=True,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
    except OSError as exc:
        return ToolResult(success=False, output="", error=str(exc))

    def wait() -> None:
        try:
            failed = process.wait(timeout=_BACKGROUND_SECONDS) != 0
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGTERM)
            failed = True
        notify(f"{'✗' if failed else '✓'} {purpose[:1].upper()}{purpose[1:]}")

    threading.Thread(target=wait, daemon=True).start()
    return ToolResult(
        success=True,
        output=T("Started. The user will be notified at the end. Output: {path}", path=log),
    )


class RunCommandTool(Tool):
    """Run a shell command on the user's PC (gated by safety policy & approval)."""

    def __init__(self, safety: SafetyConfig) -> None:
        self._safety = safety

    @property
    def name(self) -> str:
        return "run_command"

    @property
    def description(self) -> str:
        return (
            "Run a shell command on this Linux machine (git, systemctl, files, system info, etc.). "
            "Prefer simple, direct commands. Destructive commands are blocked. "
            "To open apps, files or pages, use open_target instead."
        )

    @property
    def risk_level(self) -> RiskLevel:
        return RiskLevel.WRITE

    @property
    def parameters_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "The shell command to run.",
                },
                "purpose": {
                    "type": "string",
                    "description": "What it does, in the user's language: an infinitive verb and "
                    "at most eight words, e.g. 'list the open ports'. The user may hear it.",
                },
                "background": {
                    "type": "boolean",
                    "description": "Use for anything that may take over 20 seconds, such as "
                    "installs, updates and conversions. Returns at once, and the user is "
                    "notified at the end.",
                },
            },
            "required": ["command", "purpose"],
        }

    def summarize(self, args: dict[str, Any]) -> str:
        cmd = str(args.get("command", "")).strip()
        return cmd if len(cmd) <= 80 else cmd[:77] + "..."

    def execute(
        self, command: str = "", purpose: str = "", background: bool = False, **_kwargs: Any
    ) -> ToolResult:
        cmd = command.strip()
        if not cmd:
            return ToolResult(success=False, output="", error=T("Empty command."))
        if is_blocked(cmd, self._safety):
            return ToolResult(
                success=False,
                output="",
                error=T("Command blocked by safety policy: {command}", command=cmd),
            )

        cwd = Path(self._safety.working_directory).expanduser()
        if not cwd.exists():
            cwd = Path.home()

        if background:
            return _run_in_background(cmd, purpose or cmd[:80], cwd)

        try:
            result = run_command(
                command=cmd,
                working_directory=cwd,
                timeout_seconds=self._safety.timeout_seconds,
                max_output_chars=self._safety.max_output_chars,
            )
        except CommandExecutionError as exc:
            return ToolResult(success=False, output="", error=str(exc))

        if result.timed_out:
            return ToolResult(
                success=False,
                output=result.stdout.strip(),
                error=T(
                    "Command timed out after {seconds}s.", seconds=self._safety.timeout_seconds
                ),
            )

        parts: list[str] = []
        if result.stdout.strip():
            parts.append(result.stdout.strip())
        if result.stderr.strip():
            parts.append(f"stderr:\n{result.stderr.strip()}")
        output = "\n".join(parts) or T("(exited with code {code})", code=result.exit_code)
        return ToolResult(
            success=result.exit_code == 0,
            output=output,
            error=result.stderr.strip() if result.exit_code != 0 else "",
        )
