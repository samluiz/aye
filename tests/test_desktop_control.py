"""Desktop tests never connect to the real session bus or capture the desktop."""

from __future__ import annotations

import asyncio
import base64
import os
import struct
import zlib
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from dbus_next import MessageType, Variant

from vox2ai import desktop_control, desktop_portal
from vox2ai.desktop_control import DESKTOP_TOOLS, DesktopControl
from vox2ai.desktop_portal import REQUEST, SESSION, PortalSession
from vox2ai.secrets import FallbackStore


def png(width: int = 100, height: int = 50) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack("!I", len(data)) + kind + data + struct.pack("!I", zlib.crc32(kind + data))
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress((b"\x00" + b"\x00" * width * 3) * height))
        + chunk(b"IEND", b"")
    )


class FakeBackend:
    def __init__(self) -> None:
        self.start = AsyncMock()
        self.capture = AsyncMock(return_value=png())
        self.move = AsyncMock()
        self.button = AsyncMock()
        self.scroll = AsyncMock()
        self.key = AsyncMock()
        self.close = AsyncMock()


@pytest.fixture(autouse=True)
def forbid_live_desktop(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("Live desktop access forbidden in tests")

    monkeypatch.setattr(desktop_portal, "MessageBus", forbidden)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", forbidden)


async def test_schemas_and_screen_encoding() -> None:
    assert [tool["function"]["name"] for tool in DESKTOP_TOOLS] == [
        "controls",
        "screen",
        "mouse",
        "keyboard",
        "wait_for_user",
    ]
    backend = FakeBackend()
    control = DesktopControl(backend)
    result = await control.execute("screen", {})
    assert base64.b64decode(result.split(",", 1)[1]) == png()
    backend.start.assert_awaited_once()
    backend.move.assert_not_awaited()


async def test_click_coordinates_and_consumed_frame() -> None:
    backend = FakeBackend()
    control = DesktopControl(backend)
    await control.execute("screen", {})
    result = await control.execute("mouse", {"action": "click", "x": 99, "y": 25})
    assert "completed" in result
    backend.move.assert_awaited_once_with(0.99, 0.5)
    assert [call.args for call in backend.button.await_args_list] == [(272, True), (272, False)]
    assert "look at the current screen" in await control.execute("keyboard", {"text": "hello"})
    backend.key.assert_not_awaited()
    backend.close.assert_not_awaited()


async def test_scroll_is_bounded_and_moves_to_selected_point() -> None:
    backend = FakeBackend()
    control = DesktopControl(backend)
    await control.execute("screen", {})
    await control.execute(
        "mouse",
        {
            "action": "scroll",
            "x": 10,
            "y": 10,
            "axis": "horizontal",
            "steps": -10,
        },
    )
    backend.move.assert_awaited_once_with(0.1, 0.2)
    backend.scroll.assert_awaited_once_with(1, -10)


@pytest.mark.parametrize(
    "args",
    [
        {"action": "click", "x": -1, "y": 0},
        {"action": "click", "x": 100, "y": 0},
        {"action": "click", "x": 1.0, "y": 0},
        {"action": "click", "x": True, "y": 0},
        {"action": "click", "x": 0, "y": 50},
        {"action": "click", "x": 0, "y": 0, "button": "extra"},
        {"action": "scroll", "x": 0, "y": 0, "steps": 11},
        {"action": "scroll", "x": 0, "y": 0, "steps": 0},
        {"action": "drag", "x": 0, "y": 0},
        {"action": "click", "x": 0, "y": 0, "count": 500},
    ],
)
async def test_invalid_mouse_rejected_before_any_input(args: dict[str, Any]) -> None:
    backend = FakeBackend()
    control = DesktopControl(backend)
    await control.execute("screen", {})
    assert (await control.execute("mouse", args)).startswith("Error")
    backend.move.assert_not_awaited()
    backend.button.assert_not_awaited()
    backend.scroll.assert_not_awaited()
    backend.close.assert_not_awaited()  # The model can correct itself.


async def test_typing_unicode_and_chord_release_order() -> None:
    backend = FakeBackend()
    control = DesktopControl(backend)
    await control.execute("screen", {})
    await control.execute("keyboard", {"text": "aé中\n\t"})
    assert [call.args for call in backend.key.await_args_list] == [
        (code, pressed)
        for code in (97, 233, 0x01004E2D, 0xFF0D, 0xFF09)
        for pressed in (True, False)
    ]
    backend.key.reset_mock()
    await control.execute("screen", {})
    await control.execute("keyboard", {"keys": ["Ctrl", "Shift", "a"]})
    assert [call.args for call in backend.key.await_args_list] == [
        (0xFFE3, True),
        (0xFFE1, True),
        (97, True),
        (97, False),
        (0xFFE1, False),
        (0xFFE3, False),
    ]


@pytest.mark.parametrize(
    "args",
    [
        {"text": "a" * 501},
        {"text": ""},
        {"text": "ok\x00"},
        {"text": "ok\ud800"},
        {"keys": ["Ctrl"]},
        {"keys": ["a", "b"]},
        {"keys": ["Ctrl", "Ctrl", "a"]},
        {"keys": ["Unknown"]},
        {"keys": []},
        {"keys": [1]},
        {"text": "x", "keys": ["a"]},
        {"text": "x", "extra": True},
    ],
)
async def test_invalid_keyboard_has_no_partial_effect(args: dict[str, Any]) -> None:
    backend = FakeBackend()
    control = DesktopControl(backend)
    await control.execute("screen", {})
    assert (await control.execute("keyboard", args)).startswith("Error")
    backend.key.assert_not_awaited()


async def test_stale_frame_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = FakeBackend()
    control = DesktopControl(backend)
    await control.execute("screen", {})
    assert control._frame is not None
    now = control._frame[2] + 61
    monkeypatch.setattr(desktop_control.time, "monotonic", lambda: now)
    assert "look at the current screen" in await control.execute("keyboard", {"text": "hello"})
    backend.key.assert_not_awaited()


async def test_resolution_change_requires_new_session() -> None:
    backend = FakeBackend()
    control = DesktopControl(backend)
    await control.execute("screen", {})
    backend.capture.return_value = png(50, 50)
    assert "dimensions changed" in await control.execute("screen", {})
    assert "closed" in await control.execute("screen", {})


async def test_cancel_and_toggle_close_cancel_active_step() -> None:
    backend = FakeBackend()
    control = DesktopControl(backend)
    entered = asyncio.Event()

    async def capture() -> bytes:
        entered.set()
        await asyncio.Future()
        return b""

    backend.capture.side_effect = capture
    task = asyncio.create_task(control.execute("screen", {}))
    await entered.wait()
    await control.close()
    assert task.cancelled()
    assert backend.close.await_count >= 1
    assert "closed" in await control.execute("screen", {})


class FakeBus:
    unique_name = ":1.42"

    def __init__(self) -> None:
        self.connected = True
        self.handler: Any = None
        self.calls: list[Any] = []
        self.session = ""
        self.denied: str | None = None
        self.no_response: str | None = None
        self.devices = 3
        self.source_type = 1
        self.stream_count = 1
        self.press_entered = asyncio.Event()
        self.block_press = False
        self.fds: list[int] = []
        self.start_extra: dict[str, Any] = {}

    async def connect(self) -> FakeBus:
        return self

    def add_message_handler(self, handler: Any) -> None:
        self.handler = handler

    def disconnect(self) -> None:
        self.connected = False

    def signal(self, interface: str, member: str, path: str, body: list[Any]) -> None:
        self.handler(
            SimpleNamespace(
                message_type=MessageType.SIGNAL,
                sender=":1.99",
                interface=interface,
                member=member,
                path=path,
                body=body,
            )
        )

    async def call(self, message: Any) -> Any:
        self.calls.append(message)
        body: list[Any] = []
        fds: list[int] = []
        if message.member == "GetNameOwner":
            body = [":1.99"]
        elif message.member in {"CreateSession", "SelectDevices", "SelectSources", "Start"}:
            options = message.body[-1]
            path = "/org/freedesktop/portal/desktop/request/1_42/" + options["handle_token"].value
            body = [path]
            results: dict[str, Any] = {}
            if message.member == "CreateSession":
                self.session = (
                    "/org/freedesktop/portal/desktop/session/1_42/"
                    + options["session_handle_token"].value
                )
                results = {"session_handle": Variant("s", self.session)}
            if message.member == "Start":
                results = {
                    **self.start_extra,
                    "devices": Variant("u", self.devices),
                    "streams": Variant(
                        "a(ua{sv})",
                        [
                            [
                                73,
                                {
                                    "size": Variant("(ii)", [200, 100]),
                                    "source_type": Variant("u", self.source_type),
                                    "pipewire-serial": Variant("t", 1234),
                                },
                            ]
                        ]
                        * self.stream_count,
                    ),
                }
            if message.member != self.no_response:
                # Deliberately dispatch before the method reply to exercise the race.
                self.signal(
                    REQUEST,
                    "Response",
                    path,
                    [
                        1 if message.member == self.denied else 0,
                        results,
                    ],
                )
        elif message.member == "OpenPipeWireRemote":
            fd = os.open(os.devnull, os.O_RDONLY)
            self.fds.append(fd)
            fds = [fd]
            body = [0]
        elif message.member == "NotifyKeyboardKeysym" and message.body[-1] == 1:
            self.press_entered.set()
            if self.block_press:
                await asyncio.Future()
        return SimpleNamespace(message_type=MessageType.METHOD_RETURN, body=body, unix_fds=fds)


@pytest.fixture
def bus(monkeypatch: pytest.MonkeyPatch) -> FakeBus:
    fake = FakeBus()
    monkeypatch.setattr(desktop_portal, "MessageBus", lambda **_: fake)
    monkeypatch.setattr(desktop_portal, "_check_capture", AsyncMock())
    monkeypatch.setattr(desktop_portal, "capture_pipewire", AsyncMock(return_value=png()))
    return fake


@pytest.mark.parametrize("remember", [True, False])
async def test_monitor_choice_is_remembered_only_in_automatic_mode(
    bus: FakeBus, monkeypatch: pytest.MonkeyPatch, remember: bool
) -> None:
    store = FallbackStore()
    monkeypatch.setattr(desktop_portal, "get_secret_store", lambda: store)
    bus.start_extra = {"restore_token": Variant("s", "once")}
    for _ in range(2):
        control = DesktopControl(remember=remember)
        await control.execute("screen", {})
        await control.close()
        bus.connected = True
    first, second = (m.body[-1] for m in bus.calls if m.member == "SelectDevices")
    assert ("persist_mode" in first) is remember
    assert "restore_token" not in first
    assert ("restore_token" in second) is remember
    assert (store.get("portal:restore_token") == "once") is remember


async def test_portal_consent_order_matching_and_two_fresh_remotes(bus: FakeBus) -> None:
    control = DesktopControl()
    for _ in range(2):
        assert (await control.execute("screen", {})).startswith("data:image/png;base64,")
        with pytest.raises(OSError):
            os.fstat(bus.fds[-1])
    calls = [message.member for message in bus.calls]
    assert calls.count("CreateSession") == 1
    assert calls.count("OpenPipeWireRemote") == 2
    assert calls.index("AddMatch") < calls.index("CreateSession")
    assert calls.index("CreateSession") < calls.index("SelectDevices")
    assert calls.index("SelectDevices") < calls.index("SelectSources") < calls.index("Start")
    assert calls.index("Start") < calls.index("OpenPipeWireRemote")
    for call in desktop_portal.capture_pipewire.await_args_list:
        assert call.args[1:] == (73, 1234)
    await control.execute("mouse", {"action": "click", "x": 50, "y": 25})
    motion = next(m for m in bus.calls if m.member == "NotifyPointerMotionAbsolute")
    assert motion.body == [bus.session, {}, 73, 100.0, 50.0]
    await control.close()
    assert not bus.connected
    assert any(m.interface == SESSION and m.member == "Close" for m in bus.calls)


@pytest.mark.parametrize("denied", ["CreateSession", "SelectDevices", "SelectSources", "Start"])
async def test_denial_at_every_stage_disconnects(bus: FakeBus, denied: str) -> None:
    bus.denied = denied
    control = DesktopControl()
    assert "denied/cancelled" in await control.execute("screen", {})
    assert not bus.connected
    assert not any(m.member == "OpenPipeWireRemote" for m in bus.calls)


@pytest.mark.parametrize(
    "attribute,value",
    [
        ("devices", 1),
        ("source_type", 2),
        ("stream_count", 0),
        ("stream_count", 2),
    ],
)
async def test_ambiguous_selection_fails_closed(bus: FakeBus, attribute: str, value: int) -> None:
    setattr(bus, attribute, value)
    control = DesktopControl()
    assert "stopped" in await control.execute("screen", {})
    assert not bus.connected
    assert not any(m.member == "OpenPipeWireRemote" for m in bus.calls)


async def test_cancel_pending_request_closes_request_and_session(bus: FakeBus) -> None:
    bus.no_response = "Start"
    control = DesktopControl()
    task = asyncio.create_task(control.execute("screen", {}))
    for _ in range(100):
        if any(m.member == "Start" for m in bus.calls):
            break
        await asyncio.sleep(0)
    assert any(m.member == "Start" for m in bus.calls)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert any(m.interface == REQUEST and m.member == "Close" for m in bus.calls)
    assert any(m.interface == SESSION and m.member == "Close" for m in bus.calls)
    assert not bus.connected


async def test_cancel_press_releases_uncertain_press_then_closes(bus: FakeBus) -> None:
    control = DesktopControl()
    await control.execute("screen", {})
    bus.block_press = True
    task = asyncio.create_task(control.execute("keyboard", {"keys": ["Ctrl", "a"]}))
    await bus.press_entered.wait()
    await control.close()
    assert task.cancelled()
    keys = [m.body[-2:] for m in bus.calls if m.member == "NotifyKeyboardKeysym"]
    assert keys == [[0xFFE3, 1], [0xFFE3, 0]]
    assert not bus.connected


async def test_revoked_session_cannot_send_input(bus: FakeBus) -> None:
    control = DesktopControl()
    await control.execute("screen", {})
    bus.signal(SESSION, "Closed", bus.session, [{}])
    assert "revoked" in await control.execute("mouse", {"action": "click", "x": 1, "y": 1})
    assert not any(m.member == "NotifyPointerMotionAbsolute" for m in bus.calls)
    assert not bus.connected


async def test_spoofed_response_is_ignored(bus: FakeBus) -> None:
    session = PortalSession()
    await session.start()
    future = asyncio.get_running_loop().create_future()
    session._pending["/fake"] = future
    bus.handler(
        SimpleNamespace(
            message_type=MessageType.SIGNAL,
            sender=":1.666",
            interface=REQUEST,
            member="Response",
            path="/fake",
            body=[0, {}],
        )
    )
    assert not future.done()
    future.cancel()
    await session.close()


class FakeProcess:
    def __init__(self, output: bytes, block: bool = False) -> None:
        self.stdout = asyncio.StreamReader()
        self.stdout.feed_data(output)
        if not block:
            self.stdout.feed_eof()
        self.returncode: int | None = None
        self.killed = False
        self.drained = False

    async def wait(self) -> int:
        self.returncode = 0
        return 0

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9
        self.stdout.feed_eof()

    async def communicate(self) -> tuple[bytes, bytes]:
        self.drained = True
        return await self.stdout.read(), b""


async def test_gstreamer_selected_fd_and_serial(monkeypatch: pytest.MonkeyPatch) -> None:
    process = FakeProcess(png())
    spawn = AsyncMock(return_value=process)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    assert await desktop_portal.capture_pipewire(123, 73, 9876) == png()
    assert "target-object=9876" in spawn.call_args.args
    assert "fd=123" in spawn.call_args.args
    assert spawn.call_args.kwargs["pass_fds"] == (123,)
    assert process.drained


async def test_gstreamer_excess_output_is_killed_and_drained(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = FakeProcess(b"a" * 1024)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    monkeypatch.setattr(desktop_portal, "MAX_PNG", 100)
    with pytest.raises(RuntimeError, match="exceeds"):
        await desktop_portal.capture_pipewire(123, 73, None)
    assert process.killed and process.drained


async def test_gstreamer_cancel_kills_and_drains(monkeypatch: pytest.MonkeyPatch) -> None:
    process = FakeProcess(b"", block=True)
    spawn = AsyncMock(return_value=process)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    task = asyncio.create_task(desktop_portal.capture_pipewire(123, 73, None))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert process.killed and process.drained


async def test_capture_failure_closes_received_fd(
    bus: FakeBus, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        desktop_portal, "capture_pipewire", AsyncMock(side_effect=RuntimeError("bad"))
    )
    control = DesktopControl()
    assert "bad" in await control.execute("screen", {})
    with pytest.raises(OSError):
        os.fstat(bus.fds[-1])
    assert not bus.connected


async def test_cancel_remote_reply_still_closes_received_fd(
    bus: FakeBus, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_call = bus.call
    opened = asyncio.Event()
    release = asyncio.Event()

    async def call(message: Any) -> Any:
        reply = await original_call(message)
        if message.member == "OpenPipeWireRemote":
            opened.set()
            await release.wait()
        return reply

    monkeypatch.setattr(bus, "call", call)
    control = DesktopControl()
    task = asyncio.create_task(control.execute("screen", {}))
    await opened.wait()
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    with pytest.raises(OSError):
        os.fstat(bus.fds[-1])
    assert not bus.connected


async def test_idle_revocation_disconnects_without_next_tool(bus: FakeBus) -> None:
    session = PortalSession()
    await session.start()
    bus.signal(SESSION, "Closed", bus.session, [{}])
    assert session._revocation_cleanup is not None
    await session._revocation_cleanup
    assert not bus.connected
