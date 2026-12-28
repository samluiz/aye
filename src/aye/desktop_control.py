"""Bounded desktop steps; the caller must approve each step and own the session toggle.

Only ``screen`` opens a consent dialog. Every input consumes a recent matched frame.
Keyboard events go to compositor focus (which may be on another monitor); callers
must confirm focus before typing. No shell, clipboard, or screenshot fallback is used.
"""

from __future__ import annotations

import asyncio
import base64
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from aye.accessibility import Accessibility, AccessibilityError
from aye.desktop_portal import PortalSession
from aye.i18n import T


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
DESKTOP_TOOL_NAMES = frozenset({"screen", "mouse", "keyboard", "controls"})
WAIT_TOOL = "wait_for_user"
DESKTOP_TOOLS: list[dict[str, Any]] = [
    _schema(
        "controls",
        "Read the active window as text, with a number for each control, and use controls by "
        "number. Faster and more precise than screen and mouse, so try it first. read lists "
        "them. press activates each id in ids, in order. type replaces the text of the field id, "
        "and submit presses Enter after it.",
        {
            "action": {"type": "string", "enum": ["read", "press", "type"]},
            "ids": {
                "type": "array",
                "items": {"type": "integer"},
                "minItems": 1,
                "maxItems": 20,
                "description": "For press.",
            },
            "id": {"type": "integer", "description": "For type."},
            "text": {"type": "string", "maxLength": 5000},
            "submit": {"type": "boolean"},
            "sensitive": _SENSITIVE,
        },
    ),
    _schema(
        "screen",
        "Capture the consent-selected monitor, for anything controls does not show. Every mouse "
        "step needs a newer image than the previous step. If a step already returned one, use it.",
        {},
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
        "Type text (max 500 characters) OR press keys (max 4). Targets current keyboard focus. "
        "A newline in text presses Enter.",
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
    _schema(
        WAIT_TOOL,
        "Hand the computer to the user and wait until they finish. Required when a step needs "
        "their password, a sign-in, a code, a captcha, a payment detail or a personal choice. "
        "Bring the right page or window to the front first.",
        {
            "message": {
                "type": "string",
                "description": "One short sentence in the user's language saying what to do. "
                "It is shown and read aloud with a Continue button, so do not repeat it in your "
                "reply or say how to tell you.",
            }
        },
    ),
]

_BETWEEN_PRESSES = 0.05
_COMMIT_SECONDS = 0.1
_PASTE_SECONDS = 0.4
_OPENING_SECONDS = 3.0  # An app that was just opened takes a while to show its window.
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
        raise InvalidStepError("Unsupported key or non-printable text")
    return ord(value) if ord(value) <= 0xFF else 0x01000000 | ord(value)


def _integer(value: Any, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise InvalidStepError(f"Expected integer between {minimum} and {maximum}")
    return int(value)


class InvalidStepError(ValueError):
    """The arguments were rejected before any input was sent."""


class DesktopControl:
    def __init__(
        self,
        backend: DesktopBackend | None = None,
        *,
        remember: bool = False,
        ask_extension: Callable[..., Awaitable[str]] | None = None,
    ) -> None:
        self._ask_extension = ask_extension
        self._backend: DesktopBackend = (
            backend if backend is not None else PortalSession(remember=remember)
        )
        self._lock = asyncio.Lock()
        self._active: asyncio.Task[Any] | None = None
        self._closed = False
        self._frame: tuple[int, int, float] | None = None
        self._pixel_size: tuple[int, int] | None = None
        self._read_at: float | None = None
        self._accessibility = Accessibility()

    async def labels(self, args: dict[str, Any]) -> list[str]:
        """Return the names of the controls a step would use."""
        numbers = args.get("ids") if args.get("action") == "press" else [args.get("id")]
        names = []
        for number in numbers if isinstance(numbers, list) else []:
            try:
                names.append(
                    str((await self._accessibility.request("name", number=number))["name"])
                )
            except AccessibilityError:
                names.append("")
        return names

    async def execute(self, name: str, args: dict[str, Any]) -> str:
        async with self._lock:
            if self._closed:
                return T("Desktop control is closed; explicitly enable a new session.")
            self._active = asyncio.current_task()
            try:
                async with asyncio.timeout(120):
                    return await self._execute(name, args)
            except asyncio.CancelledError:
                await asyncio.shield(self._shutdown())
                raise
            except AccessibilityError as exc:
                return f"Error: {exc}"
            except InvalidStepError as exc:
                return f"Error: {exc}"  # Nothing was sent, so the session can go on.
            except Exception as exc:
                await asyncio.shield(self._shutdown())
                return T("Desktop control stopped: {error}", error=exc)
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
        if name == "controls":
            return await self._controls(args)
        if name not in {"mouse", "keyboard"}:
            raise ValueError("Unknown desktop tool")
        frame, self._frame = self._frame, None
        read_at, self._read_at = self._read_at, None
        now = time.monotonic()
        if frame is not None and now - frame[2] > 60:
            frame = None
        if frame is None and (name == "mouse" or read_at is None or now - read_at > 60):
            return "Error: look at the current screen or controls before this step."
        await self._backend.start()
        if frame is not None and name == "mouse":
            await self._mouse(args, frame[0], frame[1])
        else:
            await self._keyboard(args)
        return "Desktop step completed. Look at the result before the next step."

    async def _controls(self, args: dict[str, Any]) -> str:
        action = args.get("action")
        if action == "read":
            window = await self._read_window()
            self._read_at = time.monotonic()
            lines = "\n".join(window["lines"])
            note = "\n(The list was cut. Use screen for the rest.)" if window["cut"] else ""
            if window["controls"] < 3:
                note += "\n(This window exposes few controls. Use screen and mouse instead.)"
            return f"Window: {window['app']}: {window['title']}\n{lines}{note}"
        self._frame = self._read_at = None  # What was seen before is now out of date.
        if action == "press":
            numbers = args.get("ids")
            if not isinstance(numbers, list) or not 1 <= len(numbers) <= 20:
                raise AccessibilityError("press needs ids, a list of 1 to 20 numbers.")
            for number in numbers:
                reply = await self._accessibility.request("press", number=number)
                if not reply["pressed"]:
                    await self._backend.start()
                    await self._press_keys(["Enter"])
                await asyncio.sleep(_BETWEEN_PRESSES)
        elif action == "type" and isinstance(args.get("text"), str):
            reply = await self._accessibility.request(
                "fill", number=args.get("id"), text=args["text"]
            )
            await self._backend.start()
            if not reply["filled"]:  # It has the focus now, so replace the text by typing.
                await self._press_keys(["Ctrl", "a"])
                await self._keyboard({"text": args["text"]})
            if args.get("submit"):
                await self._keyboard({"keys": ["Enter"]})
        else:
            raise AccessibilityError("Use read, press with ids, or type with id and text.")
        return "Desktop step completed. Look at the result before the next step."

    async def _mouse(self, args: dict[str, Any], width: int, height: int) -> None:
        action = args.get("action")
        allowed = {"action", "x", "y"} | ({"button"} if action == "click" else {"axis", "steps"})
        if action not in {"click", "scroll"} or args.keys() - allowed:
            raise InvalidStepError("Invalid mouse action or arguments")
        x = _integer(args.get("x"), 0, width - 1)
        y = _integer(args.get("y"), 0, height - 1)
        button = args.get("button", "left")
        axis = args.get("axis", "vertical")
        if button not in {"left", "middle", "right"} or axis not in {"vertical", "horizontal"}:
            raise InvalidStepError("Invalid button or scroll axis")
        steps = _integer(args.get("steps", 1), -10, 10)
        if steps == 0:
            raise InvalidStepError("Scroll steps must be nonzero")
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
                raise InvalidStepError("Text must contain 1 to 500 characters")
            # Validate the complete step before sending any input. Newlines are explicit Enter.
            for character in value:
                _symbol({"\n": "Enter", "\t": "Tab"}.get(character, character))
            for part in re.split(r"([\n\t])", value):
                if part in {"\n", "\t"}:
                    await self._press_keys(["Enter" if part == "\n" else "Tab"])
                elif part:
                    await self._type(part)
        elif set(args) == {"keys"}:
            keys = args["keys"]
            if (
                isinstance(keys, list)
                and len(keys) == 1
                and re.fullmatch(r"\w+(\+\w+)+", str(keys[0]))
            ):
                keys = keys[0].split("+")  # Ctrl+w written as one key.
            if (
                not isinstance(keys, list)
                or not 1 <= len(keys) <= 4
                or any(not isinstance(k, str) for k in keys)
                or len(set(keys)) != len(keys)
                or any(k not in _MODIFIERS for k in keys[:-1])
                or keys[-1] in _MODIFIERS
            ):
                raise InvalidStepError("Keys must be optional unique modifiers followed by one key")
            await self._press_keys(keys)
        else:
            raise InvalidStepError("Provide exactly one of text or keys")

    async def _press_keys(self, keys: list[str]) -> None:
        symbols = [_symbol(k) for k in keys]
        for symbol in symbols:
            await self._backend.key(symbol, True)
        for symbol in reversed(symbols):
            await self._backend.key(symbol, False)

    async def _type(self, text: str) -> None:
        """Insert text in the focused field. Key events alone lose accents on some layouts."""
        if self._ask_extension is not None:
            if await self._ask_extension("type_text", text=text) == "Typed":
                await asyncio.sleep(_COMMIT_SECONDS)  # Keep the order with a following Enter.
                return
            if not text.isascii():
                previous = await self._ask_extension("swap_clipboard", text=text)
                if not previous.startswith("Error"):
                    await self._press_keys(["Ctrl", "v"])
                    await asyncio.sleep(_PASTE_SECONDS)
                    await self._ask_extension("swap_clipboard", text=previous)
                    return
        for character in text:
            await self._press_keys([character])

    async def _read_window(self) -> dict[str, Any]:
        deadline = time.monotonic() + _OPENING_SECONDS
        while True:
            try:
                return await self._accessibility.request("read")
            except AccessibilityError:
                if time.monotonic() > deadline:
                    raise
            await asyncio.sleep(0.3)

    async def _shutdown(self) -> None:
        self._closed = True
        self._frame = self._read_at = None
        await self._accessibility.close()
        await self._backend.close()

    async def close(self) -> None:
        self._closed = True
        active = self._active
        if active is not None and active is not asyncio.current_task():
            active.cancel()
            await asyncio.gather(active, return_exceptions=True)
        async with self._lock:
            await asyncio.shield(self._shutdown())
