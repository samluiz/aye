"""Drive DesktopControl and require actual GTK delivery rather than D-Bus success alone."""

import asyncio
import base64
import contextlib
import os
import struct
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pyatspi

from vox2ai.desktop_control import DesktopControl
from vox2ai.secrets import FallbackStore, set_secret_store

TARGET = Path("/tmp/target.log")


async def wait_target(event: str) -> None:
    try:
        async with asyncio.timeout(8):
            while event not in TARGET.read_text().splitlines():
                await asyncio.sleep(0.05)
    except TimeoutError as exc:
        raise RuntimeError(f"GTK target did not report {event!r}") from exc
    print(event, flush=True)


async def exercise(control: DesktopControl) -> None:
    async def screen() -> None:
        result = await control.execute("screen", {})
        if not result.startswith("data:image/png;base64,"):
            raise RuntimeError(result)
        png = base64.b64decode(result.split(",", 1)[1], validate=True)
        if struct.unpack_from(">II", png, 16) != (1280, 800):
            raise RuntimeError("Expected a 1280×800 portal frame")
        print("Captured 1280×800 portal frame", flush=True)

    async def step(name: str, args: dict[str, Any]) -> None:
        result = await control.execute(name, args)
        if not result.startswith("Desktop step completed."):
            raise RuntimeError(result)

    await wait_target("TARGET ready")
    await screen()
    # Headless Mutter creates virtual devices on first use. Seed each device
    # and wait for GTK's Wayland seat to bind it before testing delivery.
    await step("mouse", {"action": "click", "x": 80, "y": 80})
    await wait_target("TARGET pointer bound")
    await screen()
    await step("mouse", {"action": "click", "x": 640, "y": 400})
    await wait_target("TARGET clicked")
    await screen()
    await step("mouse", {"action": "scroll", "x": 640, "y": 400, "steps": 1})
    await wait_target("TARGET scroll 0 1")
    await screen()
    await step("keyboard", {"keys": ["Escape"]})
    await wait_target("TARGET keyboard focused")
    await screen()
    await step("keyboard", {"text": "hello vox2ai\n"})
    await wait_target("TARGET submitted hello vox2ai")


async def main() -> None:
    if (
        Path.cwd() != Path("/work")
        or os.environ.get("XDG_RUNTIME_DIR") != "/tmp/runtime"
        or not Path("/tmp/runtime/wayland-0").is_socket()
        or os.environ.get("DBUS_SYSTEM_BUS_ADDRESS") != os.environ.get("DBUS_SESSION_BUS_ADDRESS")
    ):
        raise RuntimeError("Launch through scripts/test_desktop_input.sh")
    set_secret_store(FallbackStore())  # The sandbox has no keyring.
    control = DesktopControl(remember=True)
    try:
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(grant_consent())
            tasks.create_task(exercise(control))
    finally:
        await control.close()

    # A later session must reuse the remembered monitor. Nobody answers a dialog here.
    control = DesktopControl(remember=True)
    try:
        async with asyncio.timeout(10):
            result = await control.execute("screen", {})
        if not result.startswith("data:image/png;base64,"):
            raise RuntimeError(result)
        print("Restored the monitor without a dialog", flush=True)
    finally:
        await control.close()


def descendants(node: Any) -> Iterator[Any]:
    yield node
    for child in node:
        yield from descendants(child)


def activate(node: Any, name: str) -> bool:
    with contextlib.suppress(NotImplementedError):
        actions = node.queryAction()
        for index in range(actions.nActions):
            if actions.getName(index) == name:
                return bool(actions.doAction(index))
    return False


async def grant_consent() -> None:
    """Use the real GNOME dialog on the private accessibility bus."""
    async with asyncio.timeout(15):
        while True:
            desktop = pyatspi.Registry.getDesktop(0)
            for app in desktop:
                if app.name != "xdg-desktop-portal-gnome":
                    continue
                for dialog in app:
                    if dialog.name == "Remote Desktop" and approve_dialog(dialog):
                        print("Granted real portal consent for the virtual monitor", flush=True)
                        return
            await asyncio.sleep(0.1)


def approve_dialog(dialog: Any) -> bool:
    controls = list(descendants(dialog))
    monitors = [
        node
        for node in controls
        if node.name == "MetaVendor" and node.getRoleName() == "toggle button"
    ]
    if len(monitors) != 1 or not monitors[0].getState().contains(pyatspi.STATE_PRESSED):
        return False
    switches = [
        node
        for node in controls
        if node.name == "Allow Remote Interaction" and node.getRoleName() == "switch"
    ]
    if not any(node.getState().contains(pyatspi.STATE_CHECKED) for node in switches):
        any(activate(node, "toggle") for node in switches)
        return False
    return any(
        activate(node, "click")
        for node in controls
        if node.name == "Share" and node.getRoleName() == "button"
    )


if __name__ == "__main__":
    asyncio.run(main())
