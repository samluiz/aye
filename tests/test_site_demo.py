"""Checks that /demo/ keeps its promises: self-contained, unindexed and true to the product."""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from aye.agent.loop import AgentLoop
from aye.config import SafetyConfig
from aye.llm import ToolCall
from aye.voice_approval import question

ROOT = Path(__file__).parents[1]
SITE = ROOT / "site"
PAGE = (SITE / "demo/index.html").read_text(encoding="utf-8")
SCRIPT = (SITE / "demo/demo.js").read_text(encoding="utf-8")


def test_page_only_loads_its_own_files() -> None:
    assert '<meta name="robots" content="noindex">' in PAGE
    assert '<link rel="canonical" href="https://aye.samluiz.com/">' in PAGE
    loaded = re.findall(r'<(?:link rel="(?!canonical)[^>]*href|script[^>]*src)="([^"]+)"', PAGE)
    assert loaded and all((SITE / path.removeprefix("/")).is_file() for path in loaded)
    # A frame without an origin cannot load modules or font files.
    assert 'type="module"' not in PAGE
    for name in ("stage.css", "demo/demo.css", "demo/font.css"):
        styles = (SITE / name).read_text(encoding="utf-8")
        assert all(url.startswith("data:") for url in re.findall(r"url\(([^)]+)\)", styles)), name


def test_the_simulated_approval_uses_the_words_of_the_extension() -> None:
    widget = (ROOT / "gnome-extension/lib/ui/assistantWidget.js").read_text(encoding="utf-8")
    for words in ("Needs approval", "Allow for this task", "Deny", "Approve action ("):
        assert words in widget and words in PAGE + SCRIPT


@pytest.mark.parametrize("approved", [True, False])
async def test_the_simulated_deletion_really_waits_for_a_yes(approved: bool) -> None:
    desktop = AsyncMock()
    desktop.execute.return_value = "Desktop step completed."
    ask = AsyncMock(return_value=approved)
    safety = SafetyConfig(command_approval="auto")
    loop = AgentLoop(MagicMock(), MagicMock(), safety, desktop=desktop, request_approval=ask)
    await loop._handle_tool_call(ToolCall("a", "keyboard", {"keys": ["Shift", "Delete"]}))
    ask.assert_awaited_once()
    assert ask.await_args.args[0].risk == "high"
    assert desktop.execute.await_count == (2 if approved else 0)  # The step, then a new look.


@pytest.mark.parametrize(
    ("language", "action"),
    [("en", "delete the 2023 folder for good"), ("pt", "apagar de vez a pasta 2023")],
)
def test_the_simulated_question_is_the_real_one(language: str, action: str) -> None:
    assert question(action, language) in PAGE + SCRIPT


def test_the_landing_page_shows_the_same_approval() -> None:
    page = (SITE / "index.html").read_text(encoding="utf-8")
    assert question("delete the 2023 folder for good", "en").startswith(
        re.search(r'class="q">(.+?)<', page)[1]
    )
    assert "<code>Shift+Delete</code>" in page and "rm -r" not in page
