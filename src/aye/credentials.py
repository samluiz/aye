"""Credential helpers (thin wrapper around providers.resolve_api_key)."""

from __future__ import annotations

from aye.config import LLMConfig
from aye.providers import resolve_api_key

__all__ = ["resolve_api_key", "LLMConfig"]
