"""Read and operate window controls by name instead of guessing pixels."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

from dbus_next import BusType, Message, Variant  # type: ignore[attr-defined]
from dbus_next.aio import MessageBus  # type: ignore[attr-defined]

_HELPER = Path(__file__).with_name("atspi_helper.py")
_TIMEOUT = 8

# Buttons that send, spend, publish or remove. The model should flag them, but may forget.
_RISKY_LABEL = re.compile(
    r"\b(?:enviar|envie|mandar|publicar|postar|comprar|pagar|finalizar|assinar|transferir|excluir"
    r"|apagar|deletar|remover|desinstalar|instalar|esvaziar|formatar|encerrar conta|send|post"
    r"|publish|tweet|buy|pay|purchase|checkout|place order|subscribe|transfer|delete|remove"
    r"|uninstall|install|erase|empty|discard|descartar)\b",
    re.IGNORECASE,
)


def is_risky_label(name: str) -> bool:
    """Return True for a button whose label suggests a step that is hard to undo."""
    return bool(_RISKY_LABEL.search(name))


class AccessibilityError(Exception):
    """The control could not be used. The desktop session is still fine."""


class Accessibility:
    """Talk to the helper process, which starts on first use."""

    def __init__(self) -> None:
        self._process: asyncio.subprocess.Process | None = None

    async def request(self, do: str, **arguments: Any) -> dict[str, Any]:
        try:
            async with asyncio.timeout(_TIMEOUT):
                if self._process is None:
                    await self._start()
                return await self._exchange({"do": do, **arguments})
        except (TimeoutError, OSError, ValueError) as exc:
            await self.close()
            raise AccessibilityError("This window did not answer. Use screen and mouse.") from exc

    async def _start(self) -> None:
        python = shutil.which("python3", path="/usr/bin:/usr/local/bin")
        if python is None:
            raise AccessibilityError("Window controls are unavailable. Use screen and mouse.")
        self._process = await asyncio.create_subprocess_exec(
            python,
            "-I",
            str(_HELPER),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=2**22,
        )
        await self._receive()

    async def _exchange(self, payload: dict[str, Any]) -> dict[str, Any]:
        assert self._process is not None and self._process.stdin is not None
        self._process.stdin.write(json.dumps(payload).encode() + b"\n")
        await self._process.stdin.drain()
        return await self._receive()

    async def _receive(self) -> dict[str, Any]:
        assert self._process is not None and self._process.stdout is not None
        reply = json.loads(await self._process.stdout.readline())
        if error := reply.get("error"):
            if error == "unavailable":
                error = "Window controls are unavailable. Use screen and mouse."
            raise AccessibilityError(str(error))
        return dict(reply)

    async def close(self) -> None:
        process, self._process = self._process, None
        if process is not None:
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
            await process.communicate()


async def enable() -> None:
    """Ask apps to expose their controls until logout. Browsers notice when they next start."""
    with contextlib.suppress(Exception):
        async with asyncio.timeout(5):
            bus = await MessageBus(bus_type=BusType.SESSION).connect()
            try:
                await bus.call(
                    Message(
                        destination="org.a11y.Bus",
                        path="/org/a11y/bus",
                        interface="org.freedesktop.DBus.Properties",
                        member="Set",
                        signature="ssv",
                        body=["org.a11y.Status", "IsEnabled", Variant("b", True)],
                    )
                )
            finally:
                bus.disconnect()  # type: ignore[no-untyped-call]
