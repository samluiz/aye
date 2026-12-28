class AyeError(Exception):
    """Base exception for all Aye errors."""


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
