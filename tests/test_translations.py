"""Every text of the interface needs a Portuguese translation, and the languages stay apart."""

from __future__ import annotations

import ast
import asyncio
import gettext
import re
from pathlib import Path

import pytest
from test_auto_mode import _loop
from test_desktop_server import _make_controller

from aye import i18n
from aye.agent import ApprovalRequest
from aye.desktop_protocol import AnswerApprovalCommand, ErrorEvent, SetInterfaceLanguageCommand
from aye.errors import AyeError, LLMError
from aye.i18n import shown, system_language

ROOT = Path(__file__).resolve().parent.parent
PO = ROOT / "po" / "pt_BR.po"
CATALOGS = [
    ROOT / folder / "locale" / "pt_BR" / "LC_MESSAGES" / "aye.mo"
    for folder in ("src/aye", "gnome-extension")
]
UPDATE = "Run scripts/update_translations.sh and fill in po/pt_BR.po."


@pytest.fixture(autouse=True)
def english_again():
    yield
    i18n.set_language("en")


def _messages_of(path: Path) -> dict[str, str]:
    """Read the simple subset of the .po format that the update script writes."""
    messages, current, field = {}, {"msgid": "", "msgstr": ""}, ""
    for line in [*path.read_text().splitlines(), ""]:
        if match := re.match(r'(msgid|msgstr)? ?(".*")$', line):
            field = match[1] or field
            current[field] += ast.literal_eval(match[2])
        elif not line:
            messages[current["msgid"]] = current["msgstr"]
            current = {"msgid": "", "msgstr": ""}
    messages.pop("")
    return messages


def _error_names() -> set[str]:
    names = {"AyeError"}
    for node in ast.parse((ROOT / "src/aye/errors.py").read_text()).body:
        if isinstance(node, ast.ClassDef):
            names.add(node.name)
    return names


def _python_texts() -> dict[str, str]:
    marked = {"T"} | _error_names()
    texts = {}
    for path in (ROOT / "src/aye").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if not (isinstance(node, ast.Call) and node.args):
                continue
            name = getattr(node.func, "id", getattr(node.func, "attr", ""))
            text = node.args[0]
            if name not in marked:
                continue
            where = f"{path.relative_to(ROOT)}:{node.lineno}"
            built = isinstance(text, (ast.JoinedStr, ast.BinOp, ast.IfExp))
            assert not built, f"{where}: use a template with {{names}}"
            if isinstance(text, ast.Constant) and text.value:
                texts[text.value] = where
    return texts


def _script_texts() -> dict[str, str]:
    texts = {}
    for path in (ROOT / "gnome-extension").rglob("*.js"):
        for match in re.finditer(
            r"""\bN?_\(\s*('(?:[^'\\\n]|\\.)*'|"[^"\n]*")""", path.read_text()
        ):
            texts[ast.literal_eval(match[1])] = str(path.relative_to(ROOT))
    return texts


def test_every_text_is_translated_and_none_is_left_over():
    used = _python_texts() | _script_texts()
    messages = _messages_of(PO)
    missing = {text: where for text, where in used.items() if not messages.get(text)}
    assert not missing, UPDATE
    assert set(messages) <= set(used), UPDATE


def test_translations_keep_the_placeholders():
    fields = re.compile(r"\{.*?\}")
    for text, translation in _messages_of(PO).items():
        assert sorted(fields.findall(text)) == sorted(fields.findall(translation)), text


@pytest.mark.parametrize("path", CATALOGS, ids=["backend", "extension"])
def test_compiled_catalogs_are_up_to_date(path):
    with path.open("rb") as file:
        catalog = gettext.GNUTranslations(file)
    compiled = {text: catalog.gettext(text) for text in _messages_of(PO)}
    assert compiled == _messages_of(PO), UPDATE


def test_extension_has_no_text_outside_the_catalog():
    """Catch a label that somebody forgot to mark."""
    names = {
        "Aye", "ChatGPT", "OpenAI", "OpenRouter", "Ollama", "Gemini", "Claude", "OpenCode Go",
        "Gemini Live", "OpenAI Realtime", "Claude Code", "Gemini (Antigravity)", "ChatGPT (Codex)",
        "Gemini API", "Whisper tiny", "Whisper base", "Whisper small", "Whisper medium",
        "Português", "English",
    }  # fmt: skip
    files = [ROOT / "gnome-extension/prefs.js", ROOT / "gnome-extension/lib/controller.js"]
    files += (ROOT / "gnome-extension/lib/ui").glob("*.js")
    for path in files:
        source = re.sub(r"^import .*?;$|//.*$|log\(.*", "", path.read_text(), flags=re.M)
        source = re.sub(r"""\bN?_\(\s*(?:'(?:[^'\\\n]|\\.)*'|"[^"\n]*")""", "", source)
        found = set(re.findall(r"'([A-Z][^'\n]*[a-z…][^'\n]*)'", source))
        assert found - names - {"Error: unavailable"} <= set(), path


def test_errors_are_english_until_they_are_shown():
    error = LLMError("Could not reach {url}.", url="http://x")
    wrapped = AyeError("Connection error: {error}", error=error)
    assert f"{wrapped}" == "Connection error: Could not reach http://x."
    assert shown(wrapped, "pt") == "Erro de conexão: Não foi possível acessar http://x."
    i18n.set_language("pt-BR")
    assert ErrorEvent(message=str(wrapped)).message == shown(wrapped, "pt")
    # What the model, a program or the user wrote is never translated or formatted.
    assert ErrorEvent(message="Done.").message == "Done."
    assert shown(AyeError("OCR failed: {error}", error="{x}"), "en") == "OCR failed: {x}"


@pytest.mark.parametrize(
    ("environment", "language"),
    [
        ({"LANG": "pt_BR.UTF-8"}, "pt"),
        ({"LANG": "en_US.UTF-8"}, "en"),
        ({"LANG": "en_US.UTF-8", "LANGUAGE": "pt_BR:en"}, "pt"),
        ({"LANG": "pt_BR.UTF-8", "LC_ALL": "C"}, "en"),
        ({"LANG": "ja_JP.UTF-8"}, "en"),
        ({}, "en"),
    ],
)
def test_automatic_follows_the_system(environment, language):
    assert system_language(environment) == language


async def test_interface_language_leaves_speech_and_settings_alone(tmp_path):
    server, events = _make_controller(tmp_path)
    before = server._config.model_dump()
    await server.handle_command(SetInterfaceLanguageCommand(language="pt").model_dump_json())
    assert i18n.interface_language() == "pt"
    assert server._config.model_dump() == before
    assert not (tmp_path / "config.toml").exists()


async def test_the_model_still_reads_english():
    i18n.set_language("pt")
    loop, _ = _loop([])
    from aye.llm import ToolCall

    result = await loop._handle_tool_call(ToolCall("a", "read_file", {"path": "/no/such"}))
    assert "Not found: /no/such" in result


@pytest.mark.parametrize(
    ("replies", "approved"),
    [
        (["sim"], True),
        (["yes"], True),
        (["não"], False),
        (["no"], False),
        (["talvez", "sim?", "yes or", "ok", "sim"], True),
        (["maybe", "não sei"], False),
    ],
)
async def test_typed_answers_pass_the_same_gate(tmp_path, replies, approved):
    server, events = _make_controller(tmp_path)
    i18n.set_language("pt")
    request = ApprovalRequest(tool="run_command", summary="ls", detail="", command="ls", risk="low")
    waiting = asyncio.create_task(server._await_user_approval(request, server._generation))
    await asyncio.sleep(0)
    for number, reply in enumerate(replies, 1):
        assert not waiting.done()
        await server.handle_command(AnswerApprovalCommand(text=reply).model_dump_json())
        if number < len(replies):
            await asyncio.sleep(0)
            assert not waiting.done()
            assert events[-1]["state"] == "approval_required"
            assert events[-1]["message"].startswith("Não ficou claro")
    assert await waiting is approved
    await server.handle_command(
        AnswerApprovalCommand(text="sim").model_dump_json()
    )  # Nothing is pending any more.
