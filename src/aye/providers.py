"""Provider templates, credential resolution, and connection testing."""

from __future__ import annotations

import os
from dataclasses import dataclass

import httpx

from aye.config import LLMConfig, ProviderId
from aye.i18n import T
from aye.secrets import get_secret_store


@dataclass(frozen=True)
class ProviderTemplate:
    provider_id: ProviderId
    display_name: str
    base_url: str
    default_model: str
    env_var: str
    requires_api_key: bool


SUBSCRIPTIONS = {"claude", "opencode", "gemini"}
# These CLIs offer no channel for Aye's own tools or images.
TEXT_ONLY = {"opencode", "gemini"}

PROVIDER_TEMPLATES: dict[ProviderId, ProviderTemplate] = {
    "gemini": ProviderTemplate("gemini", "Gemini CLI", "", "", "", False),
    "claude": ProviderTemplate("claude", "Claude Code", "", "", "", False),
    "opencode": ProviderTemplate("opencode", "OpenCode Go", "", "", "", False),
    "codex": ProviderTemplate(
        provider_id="codex",
        display_name="ChatGPT (Codex account)",
        base_url="",
        default_model="",
        env_var="",
        requires_api_key=False,
    ),
    "openai": ProviderTemplate(
        provider_id="openai",
        display_name="OpenAI",
        base_url="https://api.openai.com/v1",
        default_model="gpt-4.1-mini",
        env_var="OPENAI_API_KEY",
        requires_api_key=True,
    ),
    "google": ProviderTemplate(
        provider_id="google",
        display_name="Gemini API",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        default_model="gemini-flash-latest",
        env_var="GEMINI_API_KEY",
        requires_api_key=True,
    ),
    "openrouter": ProviderTemplate(
        provider_id="openrouter",
        display_name="OpenRouter",
        base_url="https://openrouter.ai/api/v1",
        default_model="openai/gpt-4.1-mini",
        env_var="OPENROUTER_API_KEY",
        requires_api_key=True,
    ),
    "ollama": ProviderTemplate(
        provider_id="ollama",
        display_name="Ollama (Local)",
        base_url="http://127.0.0.1:11434/v1",
        default_model="llama3.2",
        env_var="OLLAMA_API_KEY",
        requires_api_key=False,
    ),
    "lmstudio": ProviderTemplate(
        provider_id="lmstudio",
        display_name="LM Studio (Local)",
        base_url="http://127.0.0.1:1234/v1",
        default_model="local-model",
        env_var="LMSTUDIO_API_KEY",
        requires_api_key=False,
    ),
    "custom": ProviderTemplate(
        provider_id="custom",
        display_name="Custom OpenAI-Compatible",
        base_url="",
        default_model="gpt-4.1-mini",
        env_var="OPENAI_API_KEY",
        requires_api_key=False,
    ),
}


def get_template(provider_id: str) -> ProviderTemplate:
    for key, template in PROVIDER_TEMPLATES.items():
        if key == provider_id:
            return template
    return PROVIDER_TEMPLATES["openai"]


def resolve_base_url(config: LLMConfig) -> str:
    if config.base_url.strip():
        return config.base_url.strip().rstrip("/")
    return get_template(config.provider).base_url.rstrip("/")


def resolve_model(config: LLMConfig) -> str:
    if config.model.strip():
        return config.model.strip()
    return get_template(config.provider).default_model


def secret_id(config: LLMConfig) -> str:
    return f"api_key:{config.provider}:{resolve_base_url(config)}"


def resolve_api_key(config: LLMConfig, override: str | None = None) -> str:
    """Resolve an API key from explicit override, env var, keyring, or config."""
    if config.provider == "codex" or config.provider in SUBSCRIPTIONS:
        return ""
    template = get_template(config.provider)
    # Never forward another endpoint's credentials when switching providers.
    standard = config.provider != "custom" and resolve_base_url(config) == template.base_url
    env_var = config.api_key_env.strip() or (template.env_var if standard else "")
    candidates = (
        override,
        config.api_key,
        os.environ.get(env_var) if env_var else None,
    )
    for candidate in candidates:
        key = (candidate or "").strip()
        if key:
            return key
    if config.provider in {"lmstudio", "ollama"}:
        return ""
    return (get_secret_store().get(secret_id(config)) or "").strip()


def is_provider_configured(config: LLMConfig) -> bool:
    if config.provider in SUBSCRIPTIONS:
        return True
    if config.provider == "codex":
        from aye.accounts import probe_account

        return probe_account()
    template = get_template(config.provider)
    if not resolve_base_url(config) or not resolve_model(config):
        return False
    if not template.requires_api_key:
        return True
    return bool(resolve_api_key(config))


def probe_ollama_model(timeout: float = 0.4) -> str | None:
    """Return the first installed Ollama model name if Ollama is running locally."""
    try:
        resp = httpx.get("http://127.0.0.1:11434/api/tags", timeout=timeout)
        if resp.status_code != 200:
            return None
        models = resp.json().get("models", [])
        if isinstance(models, list) and models:
            name = models[0].get("name")
            if isinstance(name, str) and name.strip():
                return name.strip()
    except Exception:
        return None
    return None


def test_provider_connection(config: LLMConfig) -> tuple[bool, str]:
    """Quick connectivity & auth check against the configured LLM endpoint."""
    if config.provider in SUBSCRIPTIONS:
        from aye.subscriptions import check_subscription

        return check_subscription(config.provider)
    if config.provider == "codex":
        from aye.accounts import test_account_connection

        return test_account_connection()
    base_url = resolve_base_url(config)
    if not base_url:
        return False, T("Base URL is required for custom providers.")

    template = get_template(config.provider)
    api_key = resolve_api_key(config)
    if template.requires_api_key and not api_key:
        return False, T(
            "No API key configured (set {variable} or paste one in Settings).",
            variable=template.env_var,
        )

    headers: dict[str, str] = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    probe_url = (
        f"{base_url[:-3]}/api/tags"
        if config.provider == "ollama" and base_url.endswith("/v1")
        else f"{base_url}/models"
    )
    try:
        resp = httpx.get(probe_url, headers=headers, timeout=8.0)
        if resp.status_code == 200:
            return True, T(
                "Connected to {provider} ({model}).",
                provider=template.display_name,
                model=resolve_model(config),
            )
        if resp.status_code in (401, 403):
            return False, T("Authentication failed — check your API key.")
        return False, T("Provider returned HTTP {code}.", code=resp.status_code)
    except httpx.ConnectError:
        return False, T("Could not reach {url}.", url=base_url)
    except httpx.TimeoutException:
        return False, T("Timed out connecting to {url}.", url=base_url)
    except Exception as exc:
        return False, T("Connection error: {error}", error=exc)


def live_key(mode: str, config: LLMConfig) -> str:
    from urllib.parse import urlsplit

    endpoint = urlsplit(resolve_base_url(config))
    host = endpoint.hostname if endpoint.scheme == "https" else None
    if mode == "gemini_live":
        return (
            os.getenv("GEMINI_API_KEY")
            or os.getenv("GOOGLE_API_KEY")
            or (resolve_api_key(config) if host == "generativelanguage.googleapis.com" else "")
        )
    if mode == "openai_realtime":
        return os.getenv("OPENAI_API_KEY") or (
            resolve_api_key(config) if host == "api.openai.com" else ""
        )
    return ""
