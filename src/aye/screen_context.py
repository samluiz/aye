"""Explicit screen capture (XDG Desktop Portal + gnome-screenshot fallback) and OCR."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path

from aye.errors import AyeError
from aye.i18n import T
from aye.screen_capture_portal import HAS_DBUS_NEXT, capture_screenshot_via_portal


@dataclass(frozen=True)
class CapturedScreen:
    image_path: Path
    mime_type: str
    width: int
    height: int
    method: str


def screen_capture_available() -> bool:
    return HAS_DBUS_NEXT or shutil.which("gnome-screenshot") is not None


def ocr_available() -> bool:
    return shutil.which("tesseract") is not None


async def capture_screen() -> CapturedScreen | AyeError:
    """Capture a screenshot via XDG Desktop Portal, falling back to gnome-screenshot."""
    if HAS_DBUS_NEXT:
        result = await capture_screenshot_via_portal(timeout_seconds=30.0)
        if result.ok and result.path is not None:
            image_path = Path(result.path)
            width, height = png_dimensions(image_path)
            return CapturedScreen(
                image_path=image_path,
                mime_type="image/png",
                width=width,
                height=height,
                method="xdg-desktop-portal",
            )
        if result.error and "cancelled" in result.error.lower():
            return AyeError(result.error)

    if shutil.which("gnome-screenshot") is not None:
        return _capture_with_gnome_screenshot()

    return AyeError("Screen capture unavailable (requires XDG Desktop Portal or gnome-screenshot).")


def _capture_with_gnome_screenshot() -> CapturedScreen | AyeError:
    cache_dir = Path(tempfile.gettempdir()) / "aye-screen"
    cache_dir.mkdir(parents=True, exist_ok=True)
    image_path = cache_dir / f"screen-{uuid.uuid4().hex}.png"
    try:
        subprocess.run(
            ["gnome-screenshot", "-f", str(image_path)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            timeout=15,
        )
    except subprocess.CalledProcessError as exc:
        return AyeError((exc.stderr or "").strip() or T("Screen capture failed."))
    except subprocess.TimeoutExpired:
        return AyeError("Screen capture timed out.")
    except OSError as exc:
        return AyeError("Screen capture failed: {error}", error=exc)

    width, height = png_dimensions(image_path)
    return CapturedScreen(
        image_path=image_path,
        mime_type="image/png",
        width=width,
        height=height,
        method="gnome-screenshot",
    )


def ocr_screen(image_path: Path, language: str = "auto") -> str | AyeError:
    """Extract text from a screenshot using tesseract."""
    if not ocr_available():
        return AyeError("Install tesseract for OCR fallback (sudo dnf install tesseract).")

    lang = _ocr_language(language)
    try:
        proc = subprocess.run(
            ["tesseract", str(image_path), "stdout", "-l", lang],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.TimeoutExpired:
        return AyeError("OCR timed out.")
    except OSError as exc:
        return AyeError("OCR failed: {error}", error=exc)

    if proc.returncode != 0:
        return AyeError((proc.stderr or "").strip() or T("OCR failed."))
    return proc.stdout.strip()


def _ocr_language(language: str) -> str:
    lang = language.lower().strip()
    if lang.startswith("pt"):
        return "por"
    if lang.startswith("es"):
        return "spa"
    return "eng"


def png_dimensions(path: Path) -> tuple[int, int]:
    try:
        data = path.read_bytes()[:24]
        if data[:8] != b"\x89PNG\r\n\x1a\n":
            return 0, 0
        width = int.from_bytes(data[16:20], "big")
        height = int.from_bytes(data[20:24], "big")
        return width, height
    except Exception:
        return 0, 0
