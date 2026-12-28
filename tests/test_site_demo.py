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


HOMES = {"en": "index.html", "pt": "pt/index.html"}


def _home(language: str) -> str:
    return (SITE / HOMES[language]).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("language", "action"),
    [("en", "delete the 2023 folder for good"), ("pt", "apagar de vez a pasta 2023")],
)
def test_the_landing_page_shows_the_same_approval(language: str, action: str) -> None:
    page = _home(language)
    assert question(action, language).startswith(re.search(r'class="q">(.+?)<', page)[1])
    assert "<code>Shift+Delete</code>" in page and "rm -r" not in page


def test_both_landing_pages_have_the_same_parts_and_point_to_each_other() -> None:
    def parts(page: str) -> list[str]:
        """The structure, without the texts, the paths and the heads."""
        body = re.sub(r"<br>|<span class=\"lang\".*?</span>", "", page[page.index("<body>") :])
        return re.findall(r"</?[a-z0-9]+(?: (?:id|class|data-(?:from|to|at))=\"[^\"]*\")*", body)

    def alternates(page: str) -> list[tuple[str, str]]:
        return re.findall(r'rel="alternate" hreflang="(.+?)" href="(.+?)"', page)

    english, portuguese = _home("en"), _home("pt")
    assert parts(english) == parts(portuguese)
    home = "https://aye.samluiz.com/"
    expected = [("en", home), ("pt-BR", f"{home}pt/"), ("x-default", home)]
    assert alternates(english) == alternates(portuguese) == expected
    assert f'rel="canonical" href="{home}"' in english
    assert f'rel="canonical" href="{home}pt/"' in portuguese
    assert '<html lang="en">' in english and '<html lang="pt-BR">' in portuguese
    assert '<a href="/pt/"' in english and '<a href="/" hreflang="en"' in portuguese
    assert "navigator.language" not in (SITE / "main.js").read_text(encoding="utf-8")


def test_every_text_of_the_simulation_is_in_portuguese() -> None:
    engine = (SITE / "stage.js").read_text(encoding="utf-8")
    for source, known in ((engine, engine), (SCRIPT, engine + SCRIPT)):
        texts = re.findall(r"(?:\bt|step)\('(.+?)'\)|(?:say|reply): '(.+?)'|return '(.+?)'", source)
        assert texts
        for text in filter(None, (text for group in texts for text in group)):
            assert f"'{text}':" in known, text


def test_the_simulation_uses_the_portuguese_words_of_the_extension() -> None:
    catalog = (ROOT / "po/pt_BR.po").read_text(encoding="utf-8")
    words = (
        "Needs approval",
        "Allow for this task",
        "Deny",
        "Paused",
        "Approve action (high risk)",
    )
    for text in words:
        shown = re.search(rf'msgid "{re.escape(text)}"\nmsgstr "(.+)"', catalog)[1]
        assert f"'{text}': '{shown}'" in SCRIPT + (SITE / "stage.js").read_text(encoding="utf-8")
