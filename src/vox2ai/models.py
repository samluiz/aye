"""List the chat models available from the selected provider."""

from __future__ import annotations

import asyncio
import re
from typing import Any

import httpx

from vox2ai.config import LLMConfig
from vox2ai.errors import LLMError
from vox2ai.providers import SUBSCRIPTIONS, get_template, resolve_api_key, resolve_base_url

# Compatible endpoints list every model they host, including ones that cannot chat.
_NOT_CHAT = re.compile(
    r"embed|tts|transcri|whisper|dall-e|image|imagen|banana|moderation|realtime|audio|veo|sora"
    r"|lyria|genie|robotics|translate|computer-use|deep-research|antigravity|(^|-)(live|aqa)(-|$)"
    r"|^(babbage|davinci)",
    re.IGNORECASE,
)


def _parse(config: LLMConfig, payload: Any) -> list[dict[str, str]]:
    items = payload.get("models" if config.provider == "ollama" else "data")
    models = {}
    for item in items or []:
        model = str(item.get("id") or item.get("name") or "").removeprefix("models/")
        if model and not _NOT_CHAT.search(model):
            models[model] = str(item.get("display_name") or model)
    return [
        {"id": model, "label": label}
        for model, label in sorted(models.items(), key=lambda entry: entry[1].lower())
    ]


def _fetch(config: LLMConfig) -> list[dict[str, str]]:
    base_url = resolve_base_url(config)
    if not base_url:
        raise LLMError("Add a base URL, then save to load models.")
    key = resolve_api_key(config)
    if get_template(config.provider).requires_api_key and not key:
        raise LLMError("Add an API key to load models.")
    url = (
        f"{base_url.removesuffix('/v1')}/api/tags"
        if config.provider == "ollama"
        else f"{base_url}/models"
    )
    try:
        response = httpx.get(
            url, headers={"Authorization": f"Bearer {key}"} if key else {}, timeout=8.0
        )
        if response.status_code in (401, 403):
            raise LLMError("The API key was rejected.")
        response.raise_for_status()
        return _parse(config, response.json())
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, AttributeError, TypeError):
        name = get_template(config.provider).display_name
        raise LLMError(f"Could not load models from {name}.") from None


async def list_models(config: LLMConfig) -> list[dict[str, str]]:
    """Return ``{id, label}`` entries, raising LLMError with a displayable reason."""
    if config.provider == "codex":
        from vox2ai.accounts import list_account_models

        return await list_account_models()
    if config.provider in SUBSCRIPTIONS:
        from vox2ai.subscriptions import list_subscription_models

        return await asyncio.to_thread(list_subscription_models, config.provider)
    return await asyncio.to_thread(_fetch, config)
