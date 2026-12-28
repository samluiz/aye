"""Aye — simple, GNOME-native voice & text AI desktop agent."""

from aye.agent import AgentLoop, ApprovalRequest, ToolRegistry, build_default_registry
from aye.commands import (
    CommandResult,
    classify_command_risk,
    is_blocked,
    is_safe_command,
    requires_approval,
    run_command,
)
from aye.config import (
    AppConfig,
    LLMConfig,
    SafetyConfig,
    ServerConfig,
    VoiceConfig,
    config_path,
    ensure_config,
    load_config,
    save_config,
)
from aye.errors import (
    AgentError,
    AudioError,
    AyeError,
    CommandExecutionError,
    ConfigError,
    LLMError,
    TranscriptionError,
)

__all__ = [
    "AgentError",
    "AgentLoop",
    "ApprovalRequest",
    "AppConfig",
    "AudioError",
    "CommandExecutionError",
    "CommandResult",
    "ConfigError",
    "LLMConfig",
    "LLMError",
    "SafetyConfig",
    "ServerConfig",
    "ToolRegistry",
    "TranscriptionError",
    "VoiceConfig",
    "AyeError",
    "build_default_registry",
    "classify_command_risk",
    "config_path",
    "ensure_config",
    "is_blocked",
    "is_safe_command",
    "load_config",
    "requires_approval",
    "run_command",
    "save_config",
]
