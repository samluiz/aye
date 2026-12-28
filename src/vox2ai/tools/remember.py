"""Tool that keeps short notes about the user's preferences."""

from __future__ import annotations

from typing import Any

from vox2ai.agent.tools_base import RiskLevel, Tool, ToolResult
from vox2ai.preferences import add_preference, preferences_path, remove_preference


class RememberTool(Tool):
    """Save or remove a preference."""

    @property
    def name(self) -> str:
        return "remember"

    @property
    def description(self) -> str:
        return (
            "Save or remove a lasting preference or fact the user asks you to remember, such as "
            "their editor or city. Never save passwords, codes or one-off details."
        )

    @property
    def risk_level(self) -> RiskLevel:
        return RiskLevel.WRITE

    @property
    def parameters_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["save", "remove"]},
                "note": {
                    "type": "string",
                    "description": "One short sentence in the user's language, or, to remove, "
                    "words from the saved note.",
                },
            },
            "required": ["action", "note"],
        }

    def summarize(self, args: dict[str, Any]) -> str:
        verb = "Forget" if args.get("action") == "remove" else "Remember"
        return f"{verb}: {' '.join(str(args.get('note', '')).split())[:200]}"

    def execute(self, action: str = "", note: str = "", **_kwargs: Any) -> ToolResult:
        try:
            if action == "save":
                add_preference(note)
                return ToolResult(success=True, output=f"Saved in {preferences_path()}")
            if removed := remove_preference(note):
                return ToolResult(success=True, output="Removed: " + "; ".join(removed))
            return ToolResult(success=False, output="", error="No saved note contains that.")
        except (OSError, ValueError) as exc:
            return ToolResult(success=False, output="", error=str(exc))
