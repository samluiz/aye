"""Tool that keeps short notes about the user's preferences."""

from __future__ import annotations

from typing import Any

from aye.agent.tools_base import RiskLevel, Tool, ToolResult
from aye.i18n import T
from aye.preferences import add_preference, preferences_path, remove_preference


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
        note = " ".join(str(args.get("note", "")).split())[:200]
        if args.get("action") == "remove":
            return T("Forget: {note}", note=note)
        return T("Remember: {note}", note=note)

    def execute(self, action: str = "", note: str = "", **_kwargs: Any) -> ToolResult:
        try:
            if action == "save":
                add_preference(note)
                return ToolResult(
                    success=True, output=T("Saved in {path}", path=preferences_path())
                )
            if removed := remove_preference(note):
                return ToolResult(
                    success=True, output=T("Removed: {notes}", notes="; ".join(removed))
                )
            return ToolResult(success=False, output="", error=T("No saved note contains that."))
        except (OSError, ValueError) as exc:
            return ToolResult(success=False, output="", error=str(exc))
