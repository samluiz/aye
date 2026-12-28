import asyncio
from unittest.mock import AsyncMock

import pytest
from test_auto_mode import _loop
from test_desktop_server import _make_controller

from vox2ai import apps, speech, voice_approval
from vox2ai.agent import ApprovalRequest
from vox2ai.agent import loop as agent_loop
from vox2ai.commands import is_dangerous_target, risky_words
from vox2ai.llm import MAX_TOOL_STEPS, ToolCall
from vox2ai.tools import open_target
from vox2ai.tools.open_target import OpenTargetTool

IMAGE = "data:image/png;base64,AAAA"


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(agent_loop, "_SETTLE_SECONDS", 0)
    monkeypatch.setattr(agent_loop, "_POPUP_CLOSE_SECONDS", 0)


@pytest.fixture
def installed(tmp_path, monkeypatch):
    folder = tmp_path / "data/applications"
    folder.mkdir(parents=True)
    for app_id, body in {
        "app.zen.desktop": "Name=Zen Browser\nGenericName=Web Browser",
        "org.gnome.Calculator.desktop": "Name=Calculator\nName[pt_BR]=Calculadora",
        "org.gnome.Notes.desktop": "Name=Notes",
        "work.notes.desktop": "Name=Notes",
        "hidden.desktop": "Name=Secret\nNoDisplay=true",
    }.items():
        (folder / app_id).write_text(f"[Desktop Entry]\nType=Application\n{body}\n[Other]\nName=No")
    monkeypatch.setattr(apps, "_folders", lambda: [folder])
    monkeypatch.setattr(apps, "_default_app", lambda n: "app.zen.desktop" if n == "browser" else "")
    started = []
    monkeypatch.setattr(open_target, "launch", lambda *command: started.append(command) or True)
    return started


@pytest.mark.parametrize(
    ("name", "app_id"),
    [
        ("browser", "app.zen.desktop"),
        ("zen", "app.zen.desktop"),
        ("calculadora", "org.gnome.Calculator.desktop"),
        ("CALCULATOR", "org.gnome.Calculator.desktop"),
        ("work.notes.desktop", "work.notes.desktop"),
    ],
)
async def test_opens_apps_by_name_without_asking(installed, name, app_id):
    asked: list[ApprovalRequest] = []
    loop, _ = _loop(asked)
    result = await loop._handle_tool_call(ToolCall("a", "open_target", {"target": name}))
    assert result.startswith("Opened") and asked == []
    assert installed == [("gtk-launch", app_id)]


def test_unknown_ambiguous_or_missing_targets_start_nothing(installed):
    tool = OpenTargetTool()
    assert "No installed app" in tool.execute(target="secret").error
    ambiguous = tool.execute(target="notes").error
    assert "work.notes.desktop" in ambiguous and "org.gnome.Notes.desktop" in ambiguous
    assert "does not exist" in tool.execute(target="/no/such/file").error
    assert installed == []
    for target in ("steam://run/1", "~/x", "-x", "../x", "a\nb"):
        assert is_dangerous_target(target), target


async def test_automatic_steps_return_the_new_screen():
    loop, desktop = _loop([])
    desktop.execute.side_effect = ["Desktop step completed.", IMAGE]
    result = await loop._handle_tool_call(ToolCall("a", "keyboard", {"text": "oi"}))
    assert result == IMAGE


async def test_step_limit_tells_the_agent_to_report():
    loop, desktop = _loop([])
    for _ in range(MAX_TOOL_STEPS):
        await loop._handle_tool_call(ToolCall("a", "screen", {}))
    desktop.execute.reset_mock()
    assert "Step limit" in await loop._handle_tool_call(ToolCall("b", "screen", {}))
    desktop.execute.assert_not_awaited()


async def test_waiting_looks_at_the_screen_only_after_the_user_is_done():
    loop, desktop = _loop([])
    desktop.execute.return_value = IMAGE

    async def user(request):
        assert request.tool == "wait_for_user" and request.summary == "Entre na sua conta."
        desktop.execute.assert_not_awaited()
        return True

    loop._request_approval = user
    call = ToolCall("a", "wait_for_user", {"message": "Entre na sua conta."})
    assert await loop._handle_tool_call(call) == IMAGE
    loop._request_approval = AsyncMock(return_value=False)
    assert "did not do this" in await loop._handle_tool_call(call)


async def test_shortcut_finishes_waiting_even_when_the_task_was_allowed(tmp_path):
    controller, _ = _make_controller(tmp_path)
    controller._desktop_allowed = controller._generation  # Must not skip the wait.
    request = ApprovalRequest("wait_for_user", "Entre", "Entre", "low", "", spoken="Entre")
    waiting = asyncio.create_task(controller._await_user_approval(request, controller._generation))
    await asyncio.sleep(0.02)
    assert not waiting.done()
    await controller.handle_command('{"type":"interrupt"}')
    assert await waiting is True


async def test_shortcut_skips_the_question_and_listens(tmp_path, monkeypatch):
    controller, _ = _make_controller(tmp_path)
    controller._by_voice, controller._language = True, "pt"

    async def forever(*_args):
        await asyncio.Future()

    monkeypatch.setattr(speech, "speak", forever)
    monkeypatch.setattr("vox2ai.desktop_server._ECHO_SECONDS", 0)
    monkeypatch.setattr(controller, "_listen_for_reply", AsyncMock(return_value="Pode"))
    request = ApprovalRequest("run_command", "x", "git push", "medium", "")
    waiting = asyncio.create_task(controller._await_user_approval(request, controller._generation))
    await asyncio.sleep(0.02)
    assert not waiting.done()
    await controller.handle_command('{"type":"interrupt"}')
    assert await asyncio.wait_for(waiting, 1) is True


async def test_shortcut_answers_a_typed_request_without_a_question(tmp_path, monkeypatch):
    controller, _ = _make_controller(tmp_path)
    speak = AsyncMock()
    monkeypatch.setattr(speech, "speak", speak)
    monkeypatch.setattr(controller, "_listen_for_reply", AsyncMock(return_value="não"))
    request = ApprovalRequest("run_command", "x", "git push", "medium", "")
    waiting = asyncio.create_task(controller._await_user_approval(request, controller._generation))
    await asyncio.sleep(0.02)
    await controller.handle_command('{"type":"interrupt"}')
    assert await asyncio.wait_for(waiting, 1) is False
    speak.assert_not_awaited()


def test_question_never_relies_only_on_the_models_description():
    assert risky_words("ls && truncate -s 0 x; git push") == ["truncate", "git push"]
    caution = voice_approval.caution("truncate", "pt")
    text = voice_approval.question("listar os arquivos", "pt", warning=caution)
    assert text == "Posso listar os arquivos? O comando usa truncate. Sim ou não?"
    assert "tela" in voice_approval.caution("", "pt")
    assert voice_approval.describe("write_file", "", "write_file /a/b.txt", "pt").endswith("b.txt")
