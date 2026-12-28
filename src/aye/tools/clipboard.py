"""System clipboard tool (Wayland wl-clipboard with xclip fallback)."""

from __future__ import annotations

import shutil
import subprocess
from typing import Any

from aye.agent.tools_base import RiskLevel, Tool, ToolResult
from aye.i18n import T


class ClipboardTool(Tool):
    """Read or write the system clipboard."""

    @property
    def name(self) -> str:
        return "clipboard"

    @property
    def description(self) -> str:
        return "Read or write the desktop clipboard."

    @property
    def risk_level(self) -> RiskLevel:
        return RiskLevel.READ_ONLY

    @property
    def parameters_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["read", "write"],
                    "description": "Whether to read or write the clipboard.",
                },
                "content": {
                    "type": "string",
                    "description": "Text to copy when action is 'write'.",
                },
            },
            "required": ["action"],
        }

    def summarize(self, args: dict[str, Any]) -> str:
        return T("Copy to clipboard") if args.get("action") == "write" else T("Read clipboard")

    def execute(self, action: str = "read", content: str = "", **_kwargs: Any) -> ToolResult:
        try:
            if action == "write":
                cmd = (
                    ["wl-copy"] if shutil.which("wl-copy") else ["xclip", "-selection", "clipboard"]
                )
                # wl-copy stays in the background to serve the text. Capturing its output would
                # wait for it until the timeout.
                proc = subprocess.run(
                    cmd,
                    input=content,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=5,
                )
                if proc.returncode != 0:
                    return ToolResult(success=False, output="", error=T("Could not copy the text."))
                return ToolResult(
                    success=True, output=T("Copied {count} chars to clipboard.", count=len(content))
                )

            cmd = (
                ["wl-paste", "--no-newline"]
                if shutil.which("wl-paste")
                else ["xclip", "-selection", "clipboard", "-o"]
            )
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            if proc.returncode != 0:
                return ToolResult(
                    success=False,
                    output="",
                    error=proc.stderr.strip() or T("Clipboard is empty or unavailable."),
                )
            text = proc.stdout.strip()
            if len(text) > 8000:
                text = text[:8000] + "\n... (truncated)"
            return ToolResult(success=True, output=text or T("(clipboard is empty)"))
        except FileNotFoundError:
            return ToolResult(
                success=False,
                output="",
                error=T("Install wl-clipboard (or xclip) to access the clipboard."),
            )
        except Exception as exc:
            return ToolResult(success=False, output="", error=str(exc))
