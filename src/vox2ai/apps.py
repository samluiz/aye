"""Find installed desktop apps by name, and start programs that outlive the backend."""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import unicodedata
from dataclasses import dataclass
from pathlib import Path

# Words for the user's default apps. The model is told to use the English ones.
_DEFAULTS = {
    "x-scheme-handler/https": {"browser", "web browser", "navegador", "internet"},
    "x-scheme-handler/mailto": {"email", "e-mail", "mail"},
    "inode/directory": {"files", "file manager", "arquivos", "gerenciador de arquivos"},
}
SETTINGS_PAGES = (
    *("applications", "background", "bluetooth", "display", "keyboard", "mouse", "network"),
    *("wifi", "notifications", "online-accounts", "power", "printers", "privacy", "sound"),
    *("system", "universal-access"),
)


@dataclass(frozen=True)
class App:
    id: str
    name: str


def is_app_name(target: str) -> bool:
    """Return True when *target* can only mean an app, never a path or a URL."""
    return bool(target) and not any(c in target for c in "/:~\\\n") and target[0] not in ".-"


def _plain(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return " ".join("".join(c for c in decomposed if not unicodedata.combining(c)).split())


def _folders() -> list[Path]:
    home = Path.home()
    data_home = os.environ.get("XDG_DATA_HOME") or str(home / ".local/share")
    system = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    flatpak = [str(home / ".local/share/flatpak/exports/share"), "/var/lib/flatpak/exports/share"]
    names = [data_home, *system.split(":"), *flatpak]
    return [
        Path(name) / "applications" for name in dict.fromkeys(n.rstrip("/") for n in names if n)
    ]


def _entry(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    section = ""
    with contextlib.suppress(OSError):
        for line in path.read_text(errors="replace").splitlines():
            if line.startswith("["):
                section = line.strip()
            elif section == "[Desktop Entry]" and "=" in line:
                key, _, value = line.partition("=")
                values.setdefault(key.strip(), value.strip())
    return values


def _installed() -> dict[str, dict[str, str]]:
    apps: dict[str, dict[str, str]] = {}
    for folder in _folders():
        for path in sorted(folder.glob("*.desktop")):
            if path.name not in apps:  # The first folder wins, even to hide an app.
                apps[path.name] = _entry(path)
    return {
        app_id: entry
        for app_id, entry in apps.items()
        if entry.get("Type") == "Application"
        and entry.get("Name")
        and "true" not in (entry.get("NoDisplay"), entry.get("Hidden"))
    }


def _default_app(name: str) -> str:
    for kind, words in _DEFAULTS.items():
        if name in words:
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                result = subprocess.run(
                    ["xdg-mime", "query", "default", kind],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                return result.stdout.strip()
    return ""


def _distance(wanted: str, app_id: str, entry: dict[str, str]) -> int | None:
    """Rank how well an app matches. Lower is better and None is no match."""

    def values(key: str) -> set[str]:
        return {_plain(v) for k, v in entry.items() if k == key or k.startswith(f"{key}[")}

    stem = _plain(app_id.removesuffix(".desktop"))
    names = values("Name")
    if wanted in names | {stem, _plain(app_id)}:
        return 0
    program = Path(entry.get("Exec", "").partition(" ")[0].strip('"')).name
    if wanted in {stem.rpartition(".")[2], _plain(program)} - {"flatpak", "env", "sh", "bash"}:
        return 1
    if any(f" {wanted} " in f" {name} " for name in names):
        return 2
    keywords = {word for group in values("Keywords") for word in group.split(";")}
    if wanted in values("GenericName") | {word.strip() for word in keywords}:
        return 3
    return None


def find_apps(name: str) -> list[App]:
    """Return the best matches for *name*. More than one means it is ambiguous."""
    wanted = _plain(name)
    installed = _installed()
    default = _default_app(wanted)
    if default in installed:
        return [App(default, installed[default]["Name"])]
    ranked = [
        (rank, App(app_id, entry["Name"]))
        for app_id, entry in installed.items()
        if (rank := _distance(wanted, app_id, entry)) is not None
    ]
    best = min((rank for rank, _ in ranked), default=0)
    return [app for rank, app in ranked if rank == best]


def launch(*command: str) -> bool:
    """Start *command* in its own scope, so restarting vox2ai does not close the app."""
    scope = (
        ["systemd-run", "--user", "--scope", "--quiet", "--collect", "--"]
        if shutil.which("systemd-run") and os.environ.get("VOX2AI_SERVICE")
        else []
    )
    process = subprocess.Popen(
        [*scope, *command],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        return process.wait(timeout=1.5) == 0
    except subprocess.TimeoutExpired:
        return True  # Some launchers stay open for as long as the app does.
