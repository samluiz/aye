"""Desktop opener tool for apps, URLs, files, and folders."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from aye.agent.tools_base import RiskLevel, Tool, ToolResult
from aye.apps import SETTINGS_PAGES, find_apps, is_app_name, launch
from aye.i18n import T


class OpenTargetTool(Tool):
    """Open an app by name, or a URL, file, or folder in its default app."""

    @property
    def name(self) -> str:
        return "open_target"

    @property
    def description(self) -> str:
        return (
            "Open an installed app by name, or a URL, file or folder in its default app. "
            "Always use this instead of run_command to open something."
        )

    @property
    def risk_level(self) -> RiskLevel:
        return RiskLevel.WRITE

    @property
    def parameters_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": "App name (e.g. Spotify), 'browser', 'email' or 'files' for the "
                    "user's default ones, a URL (https://...), a path (supports ~), or a page of "
                    f"GNOME Settings: {', '.join(f'settings:{page}' for page in SETTINGS_PAGES)}.",
                },
            },
            "required": ["target"],
        }

    def summarize(self, args: dict[str, Any]) -> str:
        return T("Open {target}", target=args.get("target", ""))

    def execute(self, target: str = "", **_kwargs: Any) -> ToolResult:
        raw = target.strip()
        if not raw:
            return ToolResult(success=False, output="", error=T("No target provided."))
        path = Path(raw.removeprefix("file://")).expanduser()
        try:
            if raw.startswith("settings:"):
                page = raw.removeprefix("settings:")
                if page not in SETTINGS_PAGES or not launch("gnome-control-center", page):
                    return ToolResult(
                        success=False, output="", error=T("Could not open {target}.", target=raw)
                    )
                return ToolResult(success=True, output=T("Opened Settings at {page}", page=page))
            if is_app_name(raw) and not path.exists():
                return self._open_app(raw)
            if not shutil.which("xdg-open"):
                return ToolResult(success=False, output="", error=T("xdg-open is not installed."))
            is_url = raw.startswith(("http://", "https://", "mailto:"))
            if not is_url and "://" not in raw and not path.exists():
                return ToolResult(
                    success=False, output="", error=T("{path} does not exist.", path=path)
                )
            resolved = raw if is_url or "://" in raw else str(path)
            if not launch("xdg-open", resolved):
                return ToolResult(
                    success=False, output="", error=T("Could not open {target}.", target=resolved)
                )
            return ToolResult(success=True, output=T("Opened {target}", target=resolved))
        except Exception as exc:
            return ToolResult(success=False, output="", error=str(exc))

    def _open_app(self, name: str) -> ToolResult:
        apps = find_apps(name)
        if not apps:
            return ToolResult(
                success=False, output="", error=T("No installed app matches {name!r}.", name=name)
            )
        if len(apps) > 1:
            options = ", ".join(f"{app.name} ({app.id})" for app in apps[:8])
            return ToolResult(
                success=False,
                output="",
                error=T("Several apps match. Use one id: {options}", options=options),
            )
        app = apps[0]
        if not launch("gtk-launch", app.id):
            return ToolResult(
                success=False, output="", error=T("Could not open {target}.", target=app.name)
            )
        return ToolResult(success=True, output=T("Opened {target}", target=app.name))
