"""Minimal filesystem tools: read_file and write_file."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from aye.agent.tools_base import RiskLevel, Tool, ToolResult
from aye.i18n import T

_MAX_READ_CHARS = 32000


class ReadFileTool(Tool):
    """Read a text file or list a directory's entries."""

    @property
    def name(self) -> str:
        return "read_file"

    @property
    def description(self) -> str:
        return "Read a file's contents (or list entries if path is a directory)."

    @property
    def risk_level(self) -> RiskLevel:
        return RiskLevel.READ_ONLY

    @property
    def parameters_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "File or directory path (supports ~).",
                },
            },
            "required": ["path"],
        }

    def summarize(self, args: dict[str, Any]) -> str:
        return T("Read {path}", path=args.get("path", ""))

    def execute(self, path: str = "", **_kwargs: Any) -> ToolResult:
        if not path.strip():
            return ToolResult(success=False, output="", error=T("No path provided."))
        try:
            target = Path(path).expanduser().resolve()
            if not target.exists():
                return ToolResult(success=False, output="", error=T("Not found: {path}", path=path))
            if target.is_dir():
                entries = [
                    f"{'[dir] ' if item.is_dir() else ''}{item.name}"
                    for item in sorted(target.iterdir())[:200]
                ]
                return ToolResult(success=True, output="\n".join(entries) or T("(empty directory)"))
            content = target.read_text(errors="replace")
            if len(content) > _MAX_READ_CHARS:
                content = content[:_MAX_READ_CHARS] + "\n... (truncated)"
            return ToolResult(success=True, output=content)
        except Exception as exc:
            return ToolResult(success=False, output="", error=str(exc))


class WriteFileTool(Tool):
    """Write text content to a file (always requires user approval)."""

    @property
    def name(self) -> str:
        return "write_file"

    @property
    def description(self) -> str:
        return (
            "Write text to a file, creating folders if needed. Use append to add to a list or "
            "note without replacing it."
        )

    @property
    def risk_level(self) -> RiskLevel:
        return RiskLevel.WRITE

    @property
    def parameters_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Destination file path (supports ~).",
                },
                "content": {
                    "type": "string",
                    "description": "Full text content to write, or only the new lines to append.",
                },
                "append": {"type": "boolean", "description": "Add to the end of the file."},
            },
            "required": ["path", "content"],
        }

    def summarize(self, args: dict[str, Any]) -> str:
        path = args.get("path", "")
        return T("Add to {path}", path=path) if args.get("append") else T("Write {path}", path=path)

    def execute(
        self, path: str = "", content: str = "", append: bool = False, **_kwargs: Any
    ) -> ToolResult:
        if not path.strip():
            return ToolResult(success=False, output="", error=T("No path provided."))
        try:
            target = Path(path).expanduser().resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            if append and target.exists():
                with target.open("rb+") as file:
                    if file.seek(0, 2):
                        file.seek(-1, 2)
                        if file.read(1) != b"\n":
                            file.write(b"\n")
                    file.write(content.removesuffix("\n").encode() + b"\n")
                return ToolResult(success=True, output=T("Added to {path}", path=target))
            target.write_text(content)
            return ToolResult(
                success=True,
                output=T("Wrote {count} characters to {path}", count=len(content), path=target),
            )
        except Exception as exc:
            return ToolResult(success=False, output="", error=str(exc))
