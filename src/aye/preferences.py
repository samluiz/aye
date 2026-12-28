"""Short notes about the user, kept in a file they can read and edit."""

from __future__ import annotations

from pathlib import Path

from platformdirs import user_config_dir

from aye.i18n import T

_MAX_NOTE, _MAX_TOTAL = 200, 4000


def preferences_path() -> Path:
    return Path(user_config_dir("aye")) / "preferences.md"


def load_preferences() -> str:
    """Return the notes, cut to a size that fits every request."""
    try:
        return preferences_path().read_text(errors="replace").strip()[:_MAX_TOTAL]
    except OSError:
        return ""


def _save(lines: list[str]) -> None:
    path = preferences_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text("\n".join(lines) + "\n" if lines else "")
    path.chmod(0o600)


def add_preference(note: str) -> None:
    note = " ".join(note.split())
    if not note or len(note) > _MAX_NOTE:
        raise ValueError(T("Write one note of up to {count} characters.", count=_MAX_NOTE))
    lines = load_preferences().splitlines()
    if f"- {note}" in lines:
        return
    if sum(map(len, lines)) + len(note) > _MAX_TOTAL - 200:
        raise ValueError(
            T("The notes are full. Remove some from {path} first.", path=preferences_path())
        )
    _save([*lines, f"- {note}"])


def remove_preference(text: str) -> list[str]:
    """Remove the notes that contain *text* and return them."""
    wanted = " ".join(text.split()).casefold()
    if not wanted:
        raise ValueError(T("Say which note to remove."))
    lines = load_preferences().splitlines()
    removed = [line for line in lines if wanted in line.casefold()]
    if removed:
        _save([line for line in lines if line not in removed])
    return removed
