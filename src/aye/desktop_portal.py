"""Internal RemoteDesktop/ScreenCast transport and bounded PipeWire PNG capture.

Runtime prerequisites: XDG RemoteDesktop + ScreenCast portals, PipeWire,
gst-launch-1.0, gst-inspect-1.0, and pipewiresrc/videoconvert/pngenc/fdsink plugins.
The private PipeWire remote and selected stream are always used together.
In automatic mode the portal's restore token is kept in the system keyring, so GNOME asks
for the monitor once. Other modes ask every time and never use the token.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import uuid
from typing import Any

from dbus_next import BusType, Message, MessageType, Variant  # type: ignore[attr-defined]
from dbus_next.aio import MessageBus  # type: ignore[attr-defined]

from aye.i18n import T
from aye.secrets import get_secret_store

DEST = "org.freedesktop.portal.Desktop"
PATH = "/org/freedesktop/portal/desktop"
REMOTE = "org.freedesktop.portal.RemoteDesktop"
CAST = "org.freedesktop.portal.ScreenCast"
REQUEST = "org.freedesktop.portal.Request"
SESSION = "org.freedesktop.portal.Session"
_TOKEN_KEY = "portal:restore_token"
_KEY_LEFTSHIFT = 42
_DEVICE_SECONDS = 0.3
MAX_PNG = 32 * 1024 * 1024


async def _check_capture() -> None:
    if not shutil.which("gst-launch-1.0") or not shutil.which("gst-inspect-1.0"):
        raise RuntimeError(T("Install GStreamer tools and PipeWire, video conversion, PNG plugins"))
    for plugin in ("pipewiresrc", "videoconvert", "pngenc", "fdsink"):
        process = await asyncio.create_subprocess_exec(
            "gst-inspect-1.0",
            plugin,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            async with asyncio.timeout(5):
                if await process.wait():
                    raise RuntimeError(T("Missing GStreamer plugin: {plugin}", plugin=plugin))
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()


async def capture_pipewire(fd: int, node: int, serial: int | None) -> bytes:
    """One newly connected frame, with bounded bytes/time and child cleanup."""
    target = [f"target-object={serial}"] if serial is not None else [f"path={node}"]
    process = await asyncio.create_subprocess_exec(
        "gst-launch-1.0",
        "-q",
        "pipewiresrc",
        f"fd={fd}",
        *target,
        "num-buffers=1",
        "!",
        "videoconvert",
        "!",
        "pngenc",
        "snapshot=true",
        "!",
        "fdsink",
        "fd=1",
        pass_fds=(fd,),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(10):
            assert process.stdout is not None
            chunks: list[bytes] = []
            size = 0
            while chunk := await process.stdout.read(65536):
                size += len(chunk)
                if size > MAX_PNG:
                    raise RuntimeError(T("Captured PNG exceeds 32 MiB"))
                chunks.append(chunk)
            if await process.wait():
                raise RuntimeError(T("PipeWire frame capture failed; check GStreamer plugins"))
            png = b"".join(chunks)
            if not png.endswith(b"\x00\x00\x00\x00IEND\xaeB`\x82"):
                raise RuntimeError(T("PipeWire returned an incomplete PNG"))
            return png
    finally:
        if process.returncode is None:
            process.kill()
        # Drain stdout after killing: wait() alone can hang on a paused PIPE transport.
        await process.communicate()


def _load_token() -> str | None:
    with contextlib.suppress(Exception):  # Without a keyring, GNOME simply asks again.
        return get_secret_store().get(_TOKEN_KEY)
    return None


def _save_token(token: str) -> None:
    with contextlib.suppress(Exception):
        get_secret_store().save(_TOKEN_KEY, token)


class PortalSession:
    def __init__(self, *, remember: bool = False) -> None:
        self._remember = remember
        self._bus: Any = None
        self._owner = ""
        self._session = ""
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._node = 0
        self._serial: int | None = None
        self._size = (0, 0)
        self._ready = False
        self._revoked = False
        self._held: list[tuple[str, int]] = []
        self._close_lock = asyncio.Lock()
        self._revocation_cleanup: asyncio.Task[None] | None = None

    async def _call(
        self,
        interface: str,
        member: str,
        signature: str = "",
        body: list[Any] | None = None,
        *,
        path: str = PATH,
        destination: str | None = None,
    ) -> Any:
        async with asyncio.timeout(5):
            reply = await self._bus.call(
                Message(
                    destination=destination or self._owner or DEST,
                    path=path,
                    interface=interface,
                    member=member,
                    signature=signature,
                    body=body or [],
                )
            )
        if reply is None or reply.message_type != MessageType.METHOD_RETURN:
            raise RuntimeError(T("Portal {member} failed", member=member))
        return reply

    def _signal(self, message: Any) -> None:
        if message.message_type != MessageType.SIGNAL or message.sender != self._owner:
            return
        if (
            message.interface == SESSION
            and message.member == "Closed"
            and message.path == self._session
        ):
            self._revoked = True
            for pending in self._pending.values():
                if not pending.done():
                    pending.set_exception(RuntimeError(T("Desktop portal session was revoked")))
            if self._revocation_cleanup is None:
                self._revocation_cleanup = asyncio.create_task(self.close())
        if message.interface == REQUEST and message.member == "Response":
            future = self._pending.get(message.path)
            if future is not None and not future.done():
                if len(message.body) == 2 and message.body[0] == 0:
                    future.set_result(message.body[1])
                else:
                    future.set_exception(
                        RuntimeError(T("Desktop portal permission denied/cancelled"))
                    )

    async def _request(
        self,
        interface: str,
        member: str,
        signature: str,
        body: list[Any],
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        token = "v" + uuid.uuid4().hex
        sender = self._bus.unique_name[1:].replace(".", "_")
        path = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[path] = future
        completed = False
        try:
            reply = await self._call(
                interface,
                member,
                signature,
                [*body, {**(options or {}), "handle_token": Variant("s", token)}],
            )
            if reply.body != [path]:
                raise RuntimeError(T("Portal returned an unexpected request handle"))
            async with asyncio.timeout(90):
                result = await future
            completed = True
            return result
        finally:
            self._pending.pop(path, None)
            if not future.done():
                future.cancel()
            elif not future.cancelled():
                future.exception()  # Retrieve an early response error even if the call failed.
            if not completed:
                with contextlib.suppress(Exception):
                    await self._call(REQUEST, "Close", path=path)

    async def start(self) -> None:
        if self._ready:
            self._require_ready()
            return
        if self._revoked:
            raise RuntimeError(T("Desktop portal session is closed"))
        await _check_capture()
        self._bus = MessageBus(bus_type=BusType.SESSION, negotiate_unix_fd=True)
        await self._bus.connect()
        await self._call(
            "org.freedesktop.DBus",
            "StartServiceByName",
            "su",
            [DEST, 0],
            path="/org/freedesktop/DBus",
            destination="org.freedesktop.DBus",
        )
        owner = await self._call(
            "org.freedesktop.DBus",
            "GetNameOwner",
            "s",
            [DEST],
            path="/org/freedesktop/DBus",
            destination="org.freedesktop.DBus",
        )
        self._owner = str(owner.body[0])
        self._bus.add_message_handler(self._signal)
        # Subscribe before calls: portals may send Response before their method reply.
        for interface in (REQUEST, SESSION):
            await self._call(
                "org.freedesktop.DBus",
                "AddMatch",
                "s",
                [f"type='signal',sender='{self._owner}',interface='{interface}'"],
                path="/org/freedesktop/DBus",
                destination="org.freedesktop.DBus",
            )
        token = "v" + uuid.uuid4().hex
        sender = self._bus.unique_name[1:].replace(".", "_")
        self._session = f"/org/freedesktop/portal/desktop/session/{sender}/{token}"
        created = await self._request(
            REMOTE,
            "CreateSession",
            "a{sv}",
            [],
            {
                "session_handle_token": Variant("s", token),
            },
        )
        if created["session_handle"].value != self._session:
            raise RuntimeError(T("Portal returned an unexpected session handle"))
        persistence: dict[str, Any] = {}
        if self._remember:
            persistence["persist_mode"] = Variant("u", 2)  # Until the user revokes it.
            if saved := await asyncio.to_thread(_load_token):
                persistence["restore_token"] = Variant("s", saved)
        await self._request(
            REMOTE,
            "SelectDevices",
            "oa{sv}",
            [self._session],
            {"types": Variant("u", 3), **persistence},
        )
        await self._request(
            CAST,
            "SelectSources",
            "oa{sv}",
            [self._session],
            {
                "types": Variant("u", 1),
                "multiple": Variant("b", False),
            },
        )
        started = await self._request(REMOTE, "Start", "osa{sv}", [self._session, ""])
        token_reply = started.get("restore_token")
        if self._remember and token_reply is not None:
            # Each token works once, so always keep the newest.
            await asyncio.to_thread(_save_token, str(token_reply.value))
        if started.get("devices") is None or started["devices"].value & 3 != 3:
            raise RuntimeError(T("Portal did not grant both keyboard and pointer access"))
        streams = started["streams"].value
        if len(streams) != 1:
            raise RuntimeError(T("Select exactly one monitor"))
        node, properties = streams[0]
        if properties.get("source_type") is None or properties["source_type"].value != 1:
            raise RuntimeError(T("Portal did not identify the selected source as a monitor"))
        size = properties.get("size")
        if (
            size is None
            or len(size.value) != 2
            or any(type(v) is not int or not 0 < v <= 16384 for v in size.value)
        ):
            raise RuntimeError(T("Portal did not provide usable monitor coordinate dimensions"))
        self._size = (size.value[0], size.value[1])
        self._node = int(node)
        serial = properties.get("pipewire-serial")
        self._serial = int(serial.value) if serial is not None else None
        self._ready = True
        self._require_ready()
        # GNOME creates the virtual keyboard and pointer on first use and loses that event.
        await self._notify("NotifyPointerMotion", "dd", [0.0, 0.0])
        for pressed in (1, 0):
            await self._notify("NotifyKeyboardKeycode", "iu", [_KEY_LEFTSHIFT, pressed])
        await asyncio.sleep(_DEVICE_SECONDS)

    def _require_ready(self) -> None:
        if not self._ready or self._revoked or not self._bus.connected:
            raise RuntimeError(T("Desktop portal is disconnected or permission was revoked"))

    async def capture(self) -> bytes:
        self._require_ready()
        # A PipeWire socket is consumed by its client. Never reuse a dup of the
        # same connection for a second gst-launch process.
        opening = asyncio.create_task(
            self._call(CAST, "OpenPipeWireRemote", "oa{sv}", [self._session, {}])
        )
        try:
            remote = await asyncio.shield(opening)
        except asyncio.CancelledError:
            # Preserve ownership of an FD-bearing reply that races cancellation.
            # The underlying call is itself bounded by a five-second timeout.
            with contextlib.suppress(Exception):
                late = await opening
                for fd in late.unix_fds:
                    os.close(fd)
            raise
        fds = remote.unix_fds
        try:
            fd = fds[remote.body[0]]
            self._require_ready()
            png = await capture_pipewire(fd, self._node, self._serial)
            self._require_ready()
            return png
        finally:
            for fd in fds:
                os.close(fd)

    async def _notify(self, member: str, signature: str, body: list[Any]) -> None:
        self._require_ready()
        await self._call(REMOTE, member, "oa{sv}" + signature, [self._session, {}, *body])

    async def move(self, x: float, y: float) -> None:
        if not (0 <= x < 1 and 0 <= y < 1):
            raise ValueError("Pointer coordinates outside selected monitor")
        await self._notify(
            "NotifyPointerMotionAbsolute",
            "udd",
            [
                self._node,
                x * self._size[0],
                y * self._size[1],
            ],
        )

    async def _input(self, member: str, code: int, pressed: bool) -> None:
        item = (member, code)
        # Track before awaiting: cancellation can race a successful portal delivery.
        if pressed and item not in self._held:
            self._held.append(item)
        await self._notify(member, "iu", [code, int(pressed)])
        if not pressed and item in self._held:
            self._held.remove(item)

    async def button(self, code: int, pressed: bool) -> None:
        await self._input("NotifyPointerButton", code, pressed)

    async def key(self, keysym: int, pressed: bool) -> None:
        await self._input("NotifyKeyboardKeysym", keysym, pressed)

    async def scroll(self, axis: int, steps: int) -> None:
        await self._notify("NotifyPointerAxisDiscrete", "ui", [axis, steps])

    async def close(self) -> None:
        async with self._close_lock:
            self._ready = False
            self._revoked = True
            if self._bus is not None:
                try:
                    # Best effort releases even after revocation; Close/disconnect is the fallback.
                    async with asyncio.timeout(5):
                        for member, code in reversed(self._held):
                            with contextlib.suppress(Exception):
                                await self._call(
                                    REMOTE,
                                    member,
                                    "oa{sv}iu",
                                    [
                                        self._session,
                                        {},
                                        code,
                                        0,
                                    ],
                                )
                        if self._session:
                            await self._call(SESSION, "Close", path=self._session)
                except Exception:
                    pass
                finally:
                    self._bus.disconnect()
                    self._bus = None
            self._held.clear()
