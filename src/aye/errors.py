from __future__ import annotations

from typing import Any

from aye.i18n import T


class AyeError(Exception):
    """Base exception for all Aye errors. Its message is English, and ``shown`` translates it."""

    def __init__(self, text: str = "", **values: Any) -> None:
        super().__init__(text if isinstance(text, T) else T(text, **values))


class ConfigError(AyeError):
    """Configuration related errors."""


class AudioError(AyeError):
    """Audio recording or device errors."""


class TranscriptionError(AyeError):
    """Speech-to-text transcription errors."""


class LLMError(AyeError):
    """LLM API communication errors."""


class CommandExecutionError(AyeError):
    """Command execution errors (timeout, blocked, etc)."""


class AgentError(AyeError):
    """Agent loop or tool errors."""


class NoSpeechError(AudioError):
    """The recording holds nothing to transcribe."""
