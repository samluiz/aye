"""Tool for reminders and alerts when a download or program finishes."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from aye.agent.tools_base import RiskLevel, Tool, ToolResult
from aye.i18n import T
from aye.reminders import REPEATS, Reminders


class RemindTool(Tool):
    """Create, list and cancel notifications."""

    def __init__(self, reminders: Reminders) -> None:
        self._reminders = reminders

    @property
    def name(self) -> str:
        return "remind"

    @property
    def description(self) -> str:
        return (
            "Notify the user later: at a time, or when running downloads or a program finish. "
            "Use it for reminders, timers and alarms, never sleep, at or cron. "
            "For 'add', give exactly one of in_minutes, at or when_done."
        )

    @property
    def risk_level(self) -> RiskLevel:
        return RiskLevel.READ_ONLY

    @property
    def parameters_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["add", "list", "cancel"]},
                "message": {
                    "type": "string",
                    "description": "What the notification says, in the user's language.",
                },
                "in_minutes": {"type": "number", "exclusiveMinimum": 0},
                "at": {"type": "string", "description": "Local time as YYYY-MM-DDTHH:MM."},
                "repeat": {"type": "string", "enum": list(REPEATS), "description": "With at."},
                "when_done": {
                    "type": "string",
                    "description": "'downloads', or the exact name of a running program.",
                },
                "id": {"type": "integer", "description": "The reminder to cancel."},
            },
            "required": ["action"],
        }

    def summarize(self, args: dict[str, Any]) -> str:
        if args.get("action") == "add":
            return T("Remind: {message}", message=str(args.get("message", ""))[:100])
        return T("Cancel a reminder") if args.get("action") == "cancel" else T("List reminders")

    def execute(self, action: str = "", **args: Any) -> ToolResult:
        try:
            if action == "add":
                return ToolResult(success=True, output=self._add(args))
            if action == "cancel":
                if self._reminders.cancel(int(args.get("id") or 0)):
                    return ToolResult(success=True, output=T("Cancelled."))
                raise ValueError(T("There is no reminder with that id. List them first."))
            lines = [self._describe(item) for item in self._reminders.pending()]
            return ToolResult(success=True, output="\n".join(lines) or T("There are no reminders."))
        except (OSError, OverflowError, TypeError, ValueError) as exc:
            return ToolResult(success=False, output="", error=str(exc))

    def _add(self, args: dict[str, Any]) -> str:
        message = " ".join(str(args.get("message", "")).split())[:200]
        if not message:
            raise ValueError("Say what to remind the user about.")
        if sum(bool(args.get(key)) for key in ("in_minutes", "at", "when_done")) != 1:
            raise ValueError("Give exactly one of in_minutes, at or when_done.")
        if name := str(args.get("when_done") or ""):
            if name == "downloads":
                files = ", ".join(self._reminders.add_downloads(message))
                return T("Will notify after: {files}", files=files)
            count = self._reminders.add_process(message, name)
            return T("Will notify when {count} running {name} finish.", count=count, name=name)
        if args.get("at"):
            due = datetime.fromisoformat(str(args["at"]))
            due = due.astimezone().replace(tzinfo=None) if due.tzinfo else due
        else:
            due = datetime.now() + timedelta(minutes=float(args["in_minutes"]))
        self._reminders.add_time(message, due, str(args.get("repeat") or ""))
        return T("Will notify at {time}.", time=f"{due:%Y-%m-%d %H:%M:%S}")

    @staticmethod
    def _describe(item: dict[str, Any]) -> str:
        if "due" in item:
            when = f"{datetime.fromtimestamp(item['due']):%Y-%m-%d %H:%M}"
            when += f", every {item['repeat']}" if item.get("repeat") else ""
        else:
            when = "when downloads finish" if "files" in item else f"when {item['process']} ends"
        return f"{item['id']}. {item['message']} ({when})"
