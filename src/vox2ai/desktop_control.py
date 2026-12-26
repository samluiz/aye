"""Bounded desktop steps; the caller must approve each step and own the session toggle.

Only ``screen`` opens a consent dialog. Every input consumes a recent matched frame.
Keyboard events go to compositor focus (which may be on another monitor); callers
must confirm focus before typing. No shell, clipboard, or screenshot fallback is used.
"""

from __future__ import annotations

import asyncio
import base64
import time
from typing import Any, Protocol

from vox2ai.desktop_portal import PortalSession


class DesktopBackend(Protocol):
    async def start(self) -> None: ...
    async def capture(self) -> bytes: ...
    async def move(self, x: float, y: float) -> None: ...
    async def button(self, code: int, pressed: bool) -> None: ...
    async def scroll(self, axis: int, steps: int) -> None: ...
    async def key(self, keysym: int, pressed: bool) -> None: ...
    async def close(self) -> None: ...


def _schema(name: str, description: str, properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "additionalProperties": False,
            },
        },
    }


_SENSITIVE = {
    "type": "string",
    "description": "Required when this step sends or publishes something, buys or pays, deletes, "
    "submits credentials, installs, or changes security or account settings. Say what it does "
    "in a few words, in the user's language. Omit it for ordinary steps.",
}
DESKTOP_TOOL_NAMES = frozenset({"screen", "mouse", "keyboard"})
DESKTOP_TOOLS: list[dict[str, Any]] = [
    _schema(
        "screen", "Capture the consent-selected monitor. Required before every input step.", {}
    ),
    _schema(
        "mouse",
        "One click or scroll at x,y pixels in the last screen image. Requires action,x,y.",
        {
            "action": {"type": "string", "enum": ["click", "scroll"]},
            "x": {"type": "integer", "minimum": 0},
            "y": {"type": "integer", "minimum": 0},
            "button": {"type": "string", "enum": ["left", "middle", "right"]},
            "axis": {"type": "string", "enum": ["vertical", "horizontal"]},
            "steps": {"type": "integer", "minimum": -10, "maximum": 10},
            "sensitive": _SENSITIVE,
        },
    ),
    _schema(
        "keyboard",
        "Type text (max 500 characters) OR press keys (max 4). Targets current keyboard focus.",
        {
            "text": {"type": "string", "minLength": 1, "maxLength": 500},
            "keys": {
                "type": "array",
                "items": {"type": "string"},
                "minItems": 1,
                "maxItems": 4,
                "description": "Characters or Enter, Tab, Escape, Backspace, Delete, arrows, "
                "Home, End, PageUp, PageDown, Space; optional Ctrl, Alt, Shift, Super first.",
            },
            "sensitive": _SENSITIVE,
        },
    ),
]

_KEYS = {
    "Enter": 0xFF0D,
    "Tab": 0xFF09,
    "Escape": 0xFF1B,
    "Backspace": 0xFF08,
    "Delete": 0xFFFF,
    "Left": 0xFF51,
    "Up": 0xFF52,
    "Right": 0xFF53,
    "Down": 0xFF54,
    "Home": 0xFF50,
    "End": 0xFF57,
    "PageUp": 0xFF55,
    "PageDown": 0xFF56,
    "Space": 0x20,
    "Ctrl": 0xFFE3,
    "Alt": 0xFFE9,
    "Shift": 0xFFE1,
    "Super": 0xFFEB,
}
_MODIFIERS = {"Ctrl", "Alt", "Shift", "Super"}


def _symbol(value: str) -> int:
    if value in _KEYS:
        return _KEYS[value]
    if len(value) != 1 or not value.isprintable() or 0xD800 <= ord(value) <= 0xDFFF:
        raise ValueError("Unsupported key or non-printable text")
    return ord(value) if ord(value) <= 0xFF else 0x01000000 | ord(value)


def _integer(value: Any, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"Expected integer between {minimum} and {maximum}")
    return int(value)


class DesktopControl:
    def __init__(self, backend: DesktopBackend | None = None, *, remember: bool = False) -> None:
        self._backend: DesktopBackend = (
            backend if backend is not None else PortalSession(remember=remember)
        )
        self._lock = asyncio.Lock()
        self._active: asyncio.Task[Any] | None = None
        self._closed = False
        self._frame: tuple[int, int, float] | None = None
        self._pixel_size: tuple[int, int] | None = None

    async def execute(self, name: str, args: dict[str, Any]) -> str:
        async with self._lock:
            if self._closed:
                return "Desktop control is closed; explicitly enable a new session."
            self._active = asyncio.current_task()
            try:
                async with asyncio.timeout(120 if name == "screen" else 30):
                    return await self._execute(name, args)
            except asyncio.CancelledError:
                await asyncio.shield(self._shutdown())
                raise
            except Exception as exc:
                await asyncio.shield(self._shutdown())
                return f"Desktop control stopped: {exc}"
            finally:
                self._active = None

    async def _execute(self, name: str, args: dict[str, Any]) -> str:
        if name == "screen":
            if args:
                raise ValueError("screen takes no arguments")
            self._frame = None
            await self._backend.start()
            png = await self._backend.capture()
            if len(png) < 45 or png[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR":
                raise ValueError("Invalid captured PNG")
            width, height = int.from_bytes(png[16:20]), int.from_bytes(png[20:24])
            if not (0 < width <= 16384 and 0 < height <= 16384 and width * height <= 33_554_432):
                raise ValueError("Unsupported captured frame dimensions")
            if self._pixel_size is not None and self._pixel_size != (width, height):
                raise ValueError("Monitor dimensions changed; enable a new desktop session")
            self._pixel_size = (width, height)
            self._frame = (width, height, time.monotonic())
            return "data:image/png;base64," + base64.b64encode(png).decode("ascii")
        if name not in {"mouse", "keyboard"}:
            raise ValueError("Unknown desktop tool")
        frame, self._frame = self._frame, None
        if frame is None or time.monotonic() - frame[2] > 60:
            raise ValueError("Capture a fresh screen before each input step")
        if name == "mouse":
            await self._mouse(args, frame[0], frame[1])
        else:
            await self._keyboard(args)
        return "Desktop step completed. Capture screen before the next input step."

    async def _mouse(self, args: dict[str, Any], width: int, height: int) -> None:
        action = args.get("action")
        allowed = {"action", "x", "y"} | ({"button"} if action == "click" else {"axis", "steps"})
        if action not in {"click", "scroll"} or args.keys() - allowed:
            raise ValueError("Invalid mouse action or arguments")
        x = _integer(args.get("x"), 0, width - 1)
        y = _integer(args.get("y"), 0, height - 1)
        button = args.get("button", "left")
        axis = args.get("axis", "vertical")
        if button not in {"left", "middle", "right"} or axis not in {"vertical", "horizontal"}:
            raise ValueError("Invalid button or scroll axis")
        steps = _integer(args.get("steps", 1), -10, 10)
        if steps == 0:
            raise ValueError("Scroll steps must be nonzero")
        await self._backend.move(x / width, y / height)
        if action == "scroll":
            await self._backend.scroll(0 if axis == "vertical" else 1, steps)
        else:
            code = {"left": 272, "right": 273, "middle": 274}[button]
            await self._backend.button(code, True)
            await self._backend.button(code, False)

    async def _keyboard(self, args: dict[str, Any]) -> None:
        if set(args) == {"text"}:
            value = args["text"]
            if not isinstance(value, str) or not 1 <= len(value) <= 500:
                raise ValueError("Text must contain 1 to 500 characters")
            # Validate the complete step before sending any input. Newlines are explicit Enter.
            symbols = [_symbol({"\n": "Enter", "\t": "Tab"}.get(c, c)) for c in value]
            for symbol in symbols:
                await self._backend.key(symbol, True)
                await self._backend.key(symbol, False)
        elif set(args) == {"keys"}:
            keys = args["keys"]
            if (
                not isinstance(keys, list)
                or not 1 <= len(keys) <= 4
                or any(not isinstance(k, str) for k in keys)
                or len(set(keys)) != len(keys)
                or any(k not in _MODIFIERS for k in keys[:-1])
                or keys[-1] in _MODIFIERS
            ):
                raise ValueError("Keys must be optional unique modifiers followed by one key")
            symbols = [_symbol(k) for k in keys]
            for symbol in symbols:
                await self._backend.key(symbol, True)
            for symbol in reversed(symbols):
                await self._backend.key(symbol, False)
        else:
            raise ValueError("Provide exactly one of text or keys")

    async def _shutdown(self) -> None:
        self._closed = True
        self._frame = None
        await self._backend.close()

    async def close(self) -> None:
        self._closed = True
        active = self._active
        if active is not None and active is not asyncio.current_task():
            active.cancel()
            await asyncio.gather(active, return_exceptions=True)
        async with self._lock:
            await asyncio.shield(self._shutdown())
