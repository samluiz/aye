import asyncio
from unittest.mock import Mock

import httpx
import pytest

from vox2ai import models, subscriptions
from vox2ai.config import LLMConfig
from vox2ai.errors import LLMError


def config(provider, **values):
    return LLMConfig(provider=provider, **{"model": "", "base_url": "", "api_key": "", **values})


async def test_compatible_endpoint_lists_chat_models_only(monkeypatch):
    data = [
        {"id": "models/gemini-9-flash", "display_name": "Gemini 9 Flash"},
        {"id": "models/gemini-9-live"},
        {"id": "models/gemini-embedding-9"},
        {"id": "models/gemini-9-flash-image"},
        {"id": "alpha"},
    ]
    get = Mock(
        return_value=httpx.Response(
            200, json={"data": data}, request=httpx.Request("GET", "https://x")
        )
    )
    monkeypatch.setattr(models.httpx, "get", get)
    result = await models.list_models(
        config("custom", base_url="https://example.invalid/v1", api_key="synthetic")
    )
    assert result == [
        {"id": "alpha", "label": "alpha"},
        {"id": "gemini-9-flash", "label": "Gemini 9 Flash"},
    ]
    assert get.call_args.args[0] == "https://example.invalid/v1/models"


@pytest.mark.parametrize("status", [401, 500])
async def test_endpoint_errors_are_readable_and_hide_the_key(monkeypatch, status):
    response = httpx.Response(status, request=httpx.Request("GET", "https://x"))
    monkeypatch.setattr(models.httpx, "get", Mock(return_value=response))
    with pytest.raises(LLMError) as error:
        await models.list_models(
            config("custom", base_url="https://example.invalid/v1", api_key="synthetic")
        )
    assert "synthetic" not in str(error.value)


@pytest.mark.parametrize(
    ("provider", "output", "expected"),
    [
        ("gemini", b"gemini-x-low\tGemini X (Low)\nnoise\n", ("gemini-x-low", "Gemini X (Low)")),
        ("opencode", b"opencode-go/kimi-x\nother/model\n", ("kimi-x", "kimi-x")),
    ],
)
def test_cli_model_lists(monkeypatch, provider, output, expected):
    monkeypatch.setattr(subscriptions.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(
        subscriptions.subprocess, "run", Mock(return_value=Mock(returncode=0, stdout=output))
    )
    result = subscriptions.list_subscription_models(provider)
    assert [(m["id"], m["label"]) for m in result] == [expected]


async def test_server_reports_models_and_replaces_pending_request(tmp_path, monkeypatch):
    from test_desktop_server import _make_controller

    controller, events = _make_controller(tmp_path)

    async def listing(llm):
        if llm.provider == "gemini":
            await asyncio.Future()
        if llm.provider == "opencode":
            raise LLMError("Sign in first.")
        return [{"id": "sonnet", "label": "Sonnet"}]

    monkeypatch.setattr("vox2ai.desktop_server.list_models", listing)
    for provider in ("gemini", "claude", "opencode"):
        await controller.handle_command(
            f'{{"type":"list_models","llm":{{"provider":"{provider}"}}}}'
        )
        if provider != "gemini":
            await controller._models_task
    replies = {e["provider"]: e for e in events if e["type"] == "models"}
    assert set(replies) == {"claude", "opencode"}
    assert replies["claude"]["models"][0]["id"] == "sonnet"
    assert replies["opencode"]["message"] == "Sign in first."


async def test_switching_provider_keeps_previous_key(tmp_path, monkeypatch):
    from test_desktop_server import _make_controller

    controller, _ = _make_controller(tmp_path)
    controller._config.llm = config(
        "custom", base_url="https://example.invalid/v1", api_key="synthetic"
    )
    store = Mock()
    monkeypatch.setattr("vox2ai.desktop_server.get_secret_store", lambda: store)
    monkeypatch.setattr("vox2ai.desktop_server.save_config", Mock())
    controller._handle_update_settings({"llm": {"provider": "claude"}})
    store.save.assert_called_once_with("api_key:custom:https://example.invalid/v1", "synthetic")
