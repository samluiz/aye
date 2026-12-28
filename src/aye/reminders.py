"""Reminders and "tell me when it is done" alerts. They survive a restart."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import select
import subprocess
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from platformdirs import user_downloads_path, user_state_path

from aye.i18n import T

log = logging.getLogger("aye")

_PARTIAL = {".part", ".crdownload", ".download", ".partial"}
_FRESH_SECONDS = 120  # Older partial files belong to downloads that were abandoned.
_MAX_ITEMS = 50
_CHECK_SECONDS = 1.0
REPEATS = ("day", "weekday", "week")


def _active_downloads() -> list[str]:
    now = time.time()
    found = []
    with contextlib.suppress(OSError):
        for path in user_downloads_path().iterdir():
            with contextlib.suppress(OSError):
                if path.suffix in _PARTIAL and now - path.stat().st_mtime < _FRESH_SECONDS:
                    found.append(str(path))
    return found


def _process_start(pid: str) -> str:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[19]
    except (OSError, IndexError):
        return ""


def _processes(name: str) -> list[str]:
    """Return "pid:start" for each of the user's processes called *name*."""
    found = []
    for folder in Path("/proc").iterdir():
        with contextlib.suppress(OSError):
            if folder.name.isdigit() and folder.stat().st_uid == os.getuid():
                command = (folder / "cmdline").read_bytes().split(b"\0")
                names = {(folder / "comm").read_text().strip()}
                # The second word covers scripts, such as "python convert.py".
                names |= {Path(os.fsdecode(part)).name for part in command[:2] if part}
                if name in names and folder.name != str(os.getpid()):
                    found.append(f"{folder.name}:{_process_start(folder.name)}")
    return found


_open: list[tuple[subprocess.Popen[str], str, str]] = []  # Alerts the user has not closed yet.
_open_lock = threading.Lock()


def notify(message: str) -> None:
    """Show a notification that stays until the user closes it.

    GNOME does not bring up an alert that arrived while another one was open. So the new
    one replaces those and repeats their text.
    """
    with _open_lock, contextlib.suppress(OSError):
        _open[:] = [alert for alert in _open if alert[0].poll() is None]
        replace = [f"--replace-id={_open[-1][1]}"] if _open else []
        earlier_texts = [text for _, _, text in _open]
        for alert, _, _ in _open:
            alert.kill()  # GNOME only lets others replace it when its sender is gone.
            alert.wait()
        text = " • ".join([message, *earlier_texts])
        process = subprocess.Popen(
            ["notify-send", "--app-name=Aye", "--urgency=critical", "--icon=alarm-symbolic",
             "--hint=string:sound-name:alarm-clock-elapsed", "--print-id", "--wait", *replace,
             "--", "Aye", text],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            start_new_session=True,
        )  # fmt: skip
        assert process.stdout is not None
        ready, _, _ = select.select([process.stdout], [], [], 5)
        number = process.stdout.readline().strip() if ready else ""
        if number.isdigit():
            _open[:] = [(process, number, text)]


class Reminders:
    """Hold pending alerts. Tools call it from threads and run() from the event loop."""

    def __init__(self, path: Path | None = None, show: Callable[[str], None] = notify) -> None:
        self._path = path or user_state_path("aye") / "reminders.json"
        self._show = show
        self._lock = threading.Lock()
        self._items: list[dict[str, Any]] = []
        with contextlib.suppress(OSError, ValueError):
            self._items = json.loads(self._path.read_text())

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self._items, ensure_ascii=False))
        temporary.chmod(0o600)
        temporary.replace(self._path)

    def _add(self, item: dict[str, Any]) -> None:
        with self._lock:
            if len(self._items) >= _MAX_ITEMS:
                raise ValueError(T("There are too many reminders. Cancel some first."))
            item["id"] = max((other["id"] for other in self._items), default=0) + 1
            self._items.append(item)
            self._save()

    def add_time(self, message: str, due: datetime, repeat: str = "") -> datetime:
        if repeat and repeat not in REPEATS:
            raise ValueError(f"repeat must be one of {', '.join(REPEATS)}.")
        if due <= datetime.now():
            raise ValueError(T("{time} is in the past.", time=f"{due:%Y-%m-%d %H:%M}"))
        self._add({"message": message, "due": due.timestamp(), "repeat": repeat})
        return due

    def add_downloads(self, message: str) -> list[str]:
        files = _active_downloads()
        if not files:
            raise ValueError(T("No download is running in the Downloads folder."))
        self._add({"message": message, "files": files})
        return [Path(file).stem for file in files]

    def add_process(self, message: str, name: str) -> int:
        found = _processes(name)
        if not found:
            raise ValueError(T("No program called {name!r} is running.", name=name))
        self._add({"message": message, "process": name, "pids": found})
        return len(found)

    def pending(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._items]

    def cancel(self, number: int) -> bool:
        with self._lock:
            kept = [item for item in self._items if item["id"] != number]
            removed = len(kept) != len(self._items)
            self._items = kept
            self._save()
            return removed

    @staticmethod
    def _is_due(item: dict[str, Any], now: float) -> bool:
        if "due" in item:
            return bool(item["due"] <= now)
        if "files" in item:
            return not any(Path(file).exists() for file in item["files"])
        return not any(
            _process_start(pid) == start and start
            for pid, _, start in (entry.partition(":") for entry in item["pids"])
        )

    def check(self) -> list[str]:
        """Return the messages that are due now, and schedule the repeated ones again."""
        now, messages = time.time(), []
        with self._lock:
            for item in list(self._items):
                if not self._is_due(item, now):
                    continue
                late = now - item.get("due", now) > 300
                when = f" ({datetime.fromtimestamp(item['due']):%d/%m %H:%M})" if late else ""
                messages.append(item["message"] + when)
                if item.get("repeat"):
                    item["due"] = _next(item["due"], item["repeat"], now)
                else:
                    self._items.remove(item)
            if messages:
                self._save()
        return messages

    async def run(self) -> None:
        while True:
            if self._items:
                try:
                    for message in await asyncio.to_thread(self.check):
                        await asyncio.to_thread(self._show, message)
                except Exception:
                    log.exception("Could not check the reminders")
            await asyncio.sleep(_CHECK_SECONDS)


def _next(due: float, repeat: str, now: float) -> float:
    moment = datetime.fromtimestamp(due)
    while moment.timestamp() <= now or (repeat == "weekday" and moment.weekday() > 4):
        moment += timedelta(days=7 if repeat == "week" else 1)
    return moment.timestamp()
