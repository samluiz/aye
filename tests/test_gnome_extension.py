"""Sanity checks for the GNOME Shell extension assets, schema, and installer."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
EXT_DIR = ROOT / "gnome-extension"


def test_gschema_minimal_and_shortcut_enabled_by_default() -> None:
    schema_xml = EXT_DIR / "schemas" / "org.gnome.shell.extensions.aye.gschema.xml"
    tree = ET.parse(schema_xml)
    keys = {el.attrib["name"]: el for el in tree.findall(".//key")}
    assert set(keys.keys()) == {
        "shortcut-enabled",
        "activate-shortcut",
        "emergency-stop-shortcut",
        "backend-port",
        "interface-language",
        "sound-feedback",
    }
    assert keys["shortcut-enabled"].findtext("default") == "true"
    assert keys["emergency-stop-shortcut"].findtext("default") == '["<Control><Shift>Escape"]'
    assert (EXT_DIR / "schemas" / "gschemas.compiled").exists()


def test_no_deprecated_add_actor_in_extension() -> None:
    for js_file in EXT_DIR.rglob("*.js"):
        assert "add_actor" not in js_file.read_text(), f"Found add_actor in {js_file}"


def test_install_script_exists_and_executable() -> None:
    installer = ROOT / "install.sh"
    assert installer.exists()
    assert os.access(installer, os.X_OK)


def _run_js(source: str) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is needed for isolated extension protocol checks")
    source = _module_source("lib/i18n.js") + source  # Every module may show texts.
    result = subprocess.run(
        [node, "--input-type=module", "-e", source], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


def _module_source(relative: str) -> str:
    return re.sub(r"^import .*?;\n", "", (EXT_DIR / relative).read_text(), flags=re.MULTILINE)


def test_javascript_syntax() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is needed for JavaScript syntax validation")
    for path in EXT_DIR.rglob("*.js"):
        result = subprocess.run(
            [node, "--input-type=module", "--check"],
            input=path.read_text(),
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, f"{path}: {result.stderr}"


def test_controller_session_streaming_and_approval_protocol() -> None:
    _run_js(
        "import assert from 'node:assert/strict';\n"
        + _module_source("lib/state.js")
        + _module_source("lib/controller.js")
        + """
const controller = new Controller(null);
const sent = [];
controller._connection = {send: payload => { sent.push(payload); return true; }};
controller._onConnectionState('connected');
controller.startRecording();
assert.deepEqual(sent.at(-1), {type: 'start_recording'});
controller.startConversation();
assert.deepEqual(sent.at(-1), {type: 'start_conversation'});
controller.setDesktop(true);
assert.deepEqual(sent.at(-1), {type: 'set_desktop', enabled: true});
assert.equal(controller.state.desktop, false); // Backend confirms consent.
controller._onBackendEvent({type: 'session', voice: true, desktop: true});
assert.equal(controller.state.voice, true);
assert.equal(controller.state.desktop, true);
controller.submitPrompt(' Help ');
assert.equal(sent.at(-1).type, 'submit_prompt');
assert.equal(sent.at(-1).text, 'Help');
controller._onBackendEvent({type: 'answer_start'});
controller._onBackendEvent({type: 'answer_delta', delta: 'Hello '});
controller._onBackendEvent({type: 'answer_delta', delta: 'world'});
assert.equal(controller.state.messages.at(-1).text, 'Hello world');
assert.equal(controller.state.messages.at(-1).streaming, true);
controller._onBackendEvent({type: 'answer_done'});
assert.equal(controller.state.messages.at(-1).text, 'Hello world');
assert.equal(controller.state.messages.at(-1).streaming, false);
controller._onBackendEvent({type: 'state', state: 'speaking'});
assert.equal(controller.state.status, State.SPEAKING);
controller.interrupt();
assert.deepEqual(sent.at(-1), {type: 'interrupt'});
controller._onBackendEvent({type: 'tool_approval_required', tool: 'write_file', detail: 'file'});
assert.equal(controller.state.pendingApproval.tool, 'write_file');
controller.denyTool();
assert.deepEqual(sent.at(-1), {type: 'deny_tool'});
controller._onBackendEvent({type: 'tool_approval_required', tool: 'run_command', blocked: true});
const beforeBlocked = sent.length;
controller.approveTool();
assert.equal(sent.length, beforeBlocked);
controller.cancel();
assert.deepEqual(sent.at(-1), {type: 'cancel'});
assert.equal(controller.state.voice, false);
assert.equal(controller.state.desktop, false);
controller._onBackendEvent({type: 'session', voice: true, desktop: true});
controller._onConnectionState('disconnected');
assert.equal(controller.state.voice, false);
assert.equal(controller.state.desktop, false);
const before = sent.length;
assert.equal(controller.submitPrompt('offline'), false);
assert.equal(sent.length, before);
"""
    )


def test_websocket_authentication_retry_and_teardown() -> None:
    _run_js(
        "import assert from 'node:assert/strict';\n"
        + """
let token = '';
let callback;
let retry;
let request;
let closed = false;
const log = () => {};
const GLib = {
    get_user_runtime_dir: () => '/runtime',
    build_filenamev: parts => parts.join('/'),
    file_get_contents: path => {
        assert.equal(path, '/runtime/aye/token');
        return [true, new TextEncoder().encode(token)];
    },
    uri_parse: uri => uri,
    UriFlags: {NONE: 0},
    timeout_add: (_priority, _delay, fn) => {retry = fn; return 1;},
    source_remove: () => {retry = null;},
};
const ws = {connect: () => {}, close: () => {closed = true;}};
const Soup = {
    Message: class {
        get_request_headers() {
            return {replace: (key, value) => {request = {key, value};}};
        }
    },
    Session: class {
        abort() {}
        websocket_connect_async(_msg, _origin, _protocols, _priority, _cancel, fn) {
            callback = () => fn(this, null);
        }
        websocket_connect_finish() {return ws;}
    },
};
"""
        + _module_source("lib/connection.js")
        + """
const connection = new Connection();
connection.connect();
assert.equal(connection.state, 'disconnected');
assert.equal(request, undefined); // Never connect without a token.
assert.equal(typeof retry, 'function');
token = '  local-secret\\n';
retry();
assert.deepEqual(request, {key: 'Authorization', value: 'Bearer local-secret'});
connection.disconnect();
callback(); // A delayed connection must not survive disable/window close.
assert.equal(closed, true);
assert.equal(connection.state, 'disconnected');
connection.connect();
assert.equal(connection.state, 'disconnected');
"""
    )


def test_preferences_share_authenticated_connection_and_codex_setup() -> None:
    preferences = (EXT_DIR / "prefs.js").read_text()
    widget = (EXT_DIR / "lib/ui/assistantWidget.js").read_text()
    assert "import {Connection} from './lib/connection.js'" in preferences
    assert "websocket_connect_async" not in preferences
    assert "{id: 'codex', label: 'ChatGPT (Codex)'" in preferences
    assert "type: 'list_models'" in preferences
    assert "this._selectSetupProvider('codex')" in widget
    assert "this._controller.setDesktop(!this._controller.state.desktop)" in widget
    assert "this._controller.interrupt()" in widget


def test_streaming_updates_preserve_timeline_and_scroll_position() -> None:
    _run_js(
        "import assert from 'node:assert/strict';\n"
        + "const PopupMenu = {PopupBaseMenuItem: class {}};\n"
        + "const GObject = {registerClass: () => {}};\n"
        + _module_source("lib/state.js")
        + _module_source("lib/ui/assistantWidget.js")
        + """
const widget = Object.create(AssistantWidget.prototype);
const user = {role: 'user', text: 'Question'};
const partial = {role: 'assistant', text: 'First', streaming: true};
widget._timelineMessages = [user, partial];
widget._timelineStatus = State.ANSWERING;
widget._timelineSetup = false;
let rendered = '';
let scrolls = 0;
widget._streamingLabel = {set_text: text => {rendered = text;}};
widget._scrollArea = {
    isAtBottom: () => false,
    scrollToBottom: () => {scrolls++;},
    content: {destroy_all_children: () => {throw new Error('Timeline rebuilt during delta');}},
};
const state = {
    messages: [user, {...partial, text: 'First second'}],
    status: State.ANSWERING,
    needsSetup: false,
};
widget._renderTimeline(state);
assert.equal(rendered, 'First second');
assert.equal(scrolls, 0); // Reading older messages is not interrupted.
widget._scrollArea.isAtBottom = () => true;
state.messages = [user, {...partial, text: 'First second third'}];
widget._renderTimeline(state);
assert.equal(rendered, 'First second third');
assert.equal(scrolls, 1);
widget._renderTimeline(state); // An audio-level update must not rebuild the chat.
assert.equal(scrolls, 1);
"""
    )


def test_desktop_approval_restores_focus_and_cancel_invalidates_dispatch() -> None:
    _run_js(
        "import assert from 'node:assert/strict';\n"
        + """
let callback;
let delay;
let removed = 0;
const GLib = {
    timeout_add: (_priority, milliseconds, fn) => {delay = milliseconds; callback = fn; return 1;},
    source_remove: () => {removed++;},
};
"""
        + _module_source("lib/state.js")
        + _module_source("lib/controller.js")
        + """
const controller = new Controller(null);
const actions = [];
controller._connection = {send: payload => {actions.push(payload.type); return true;}};
controller.setPopupHandler({open: () => actions.push('open'), close: () => actions.push('close')});
controller._onConnectionState('connected');
for (const tool of ['screen', 'mouse', 'keyboard']) {
    controller._onBackendEvent({type: 'tool_approval_required', tool});
    actions.length = 0;
    controller.approveTool();
    assert.deepEqual(actions, ['close']);
    assert.equal(delay, 200);
    callback();
    assert.deepEqual(actions, ['close', 'approve_tool']);
}
controller._onBackendEvent({type: 'tool_approval_required', tool: 'screen', task_scope: true});
let approval;
controller._connection.send = payload => {approval = payload; return true;};
controller.approveTool(true);
callback();
assert.deepEqual(approval, {type: 'approve_tool', for_task: true});
controller._connection.send = payload => {actions.push(payload.type); return true;};
actions.length = 0;
controller._onBackendEvent({type: 'tool_started', tool: 'mouse'});
assert.deepEqual(actions, ['close']); // Later steps never act on the popup itself.
controller._onBackendEvent({type: 'tool_approval_required', tool: 'mouse'});
controller.approveTool();
const staleCallback = callback;
controller.cancel();
assert.equal(removed, 1);
actions.length = 0;
staleCallback();
assert.deepEqual(actions, []);
controller._onBackendEvent({type: 'answer_start'});
controller._onBackendEvent({type: 'answer_done', text: 'Finished'});
assert.equal(actions.at(-1), 'open');
controller._onBackendEvent({type: 'error', message: 'Failed'});
assert.equal(actions.at(-1), 'open');
controller._onBackendEvent({type: 'tool_approval_required', tool: 'read_file'});
actions.length = 0;
controller.approveTool();
assert.deepEqual(actions, ['approve_tool']);
"""
    )


def test_screenshot_and_dictation_do_not_require_desktop_or_tts() -> None:
    _run_js(
        "import assert from 'node:assert/strict';\n"
        + "let callback; const GLib = {timeout_add: (_p, _ms, fn) => {callback = fn; return 1;}};\n"
        + _module_source("lib/state.js")
        + _module_source("lib/controller.js")
        + """
const controller = new Controller(null);
const sent = [];
controller._connection = {send: payload => {sent.push(payload); return true;}};
controller._onConnectionState('connected');
controller.state.capabilities = {voice: true, tts: false, screen: true};
controller.startRecording();
assert.deepEqual(sent.at(-1), {type: 'start_recording'});
controller.captureScreen();
callback();
assert.deepEqual(sent.at(-1), {type: 'capture_screen'});
controller._onBackendEvent({type: 'screen_ready', context_id: 'single', image_path: '/image'});
controller._onBackendEvent({type: 'session', voice: false, desktop: false});
assert.equal(controller.state.attachedScreen.contextId, 'single');
assert.equal(controller.state.desktop, false);
controller.submitPrompt('Describe this');
assert.equal(sent.at(-1).screen_context_id, 'single');
assert.equal(sent.some(payload => payload.type === 'set_desktop'), false);
"""
    )
    widget = (EXT_DIR / "lib/ui/assistantWidget.js").read_text()
    assert "this._handsfreeBtn.visible = !!state.capabilities?.tts" in widget
    assert "this._cameraBtn.visible = !!state.capabilities?.screen;" in widget
    assert (
        "this._micBtn.reactive = connected && !state.needsSetup && !!state.capabilities?.voice"
        in widget
    )


def test_steps_stay_between_the_texts_around_them() -> None:
    _run_js(
        "import assert from 'node:assert/strict';\n"
        + _module_source("lib/state.js")
        + _module_source("lib/controller.js")
        + """
const run = (answer, cut = false) => {
    const controller = new Controller(null);
    const event = (type, rest = {}) => controller._onBackendEvent({type, ...rest});
    event('transcript', {text: 'Por que o Zen não abre?'});
    event('answer_start');
    event('answer_delta', {delta: 'Vou ver '});
    event('answer_delta', {delta: 'os logs.'});
    event('tool_started', {tool: 'run_command', summary: 'Ler os logs'});
    event('tool_finished', {tool: 'run_command', success: true, output: 'x'});
    event('answer_delta', {delta: '\\n\\nPronto, '});
    assert.equal(controller.state.messages.at(-1).streaming, true);
    if (cut)
        return controller;
    event('answer_delta', {delta: 'abriu.'});
    event('answer_done', answer);
    assert.equal(controller.state.messages.some(m => m.streaming), false);
    return controller.state.messages.map(m => m.role === 'tool' ? `[${m.summary}]` : m.text);
};
const expected = ['Por que o Zen não abre?', 'Vou ver os logs.', '[Ler os logs]', 'Pronto, abriu.'];
assert.deepEqual(run({text: 'Vou ver os logs.\\n\\nPronto, abriu.'}), expected); // Claude
assert.deepEqual(run({text: 'Pronto, abriu.'}), expected); // Providers that return only the end
assert.deepEqual(run({}), expected);

const cancelled = run({}, true);
cancelled.cancel();
const before = cancelled.state.messages.length;
cancelled._onBackendEvent({type: 'answer_delta', delta: 'late'});
assert.equal(cancelled.state.messages.length, before);
"""
    )


def test_indicator_follows_desktop_control_and_waiting() -> None:
    _run_js(
        "import assert from 'node:assert/strict';\n"
        + _module_source("lib/state.js")
        + _module_source("lib/controller.js")
        + """
const controller = new Controller(null);
const popup = [];
controller._connection = {send: () => true};
controller.setPopupHandler({open: () => popup.push('open'), close: () => popup.push('close')});
controller._onConnectionState('connected');
const event = payload => controller._onBackendEvent(payload);
const start = () => {
    event({type: 'session', voice: false, desktop: true});
    event({type: 'state', state: 'thinking'});
    event({type: 'tool_started', tool: 'mouse'});
    assert.equal(controller.state.controlling, true);
};
event({type: 'session', voice: false, desktop: true});
event({type: 'state', state: 'thinking'});
event({type: 'tool_started', tool: 'open_target'});
assert.equal(controller.state.controlling, false);
start();
popup.length = 0;
event({type: 'state', state: 'approval_required'});
event({type: 'tool_approval_required', tool: 'wait_for_user', summary: 'Sign in'});
assert.equal(controller.state.waitingFor, 'Sign in');
assert.deepEqual(popup, ['close']); // The user needs the page and the keyboard.
controller.approveTool();
assert.equal(controller.state.waitingFor, '');
assert.equal(controller.state.controlling, true);
for (const end of [
    () => event({type: 'state', state: 'idle'}),
    () => event({type: 'state', state: 'listening'}),
    () => event({type: 'session', voice: false, desktop: false}),
    () => controller.cancel(),
    () => controller._onConnectionState('disconnected'),
]) {
    start();
    end();
    assert.equal(controller.state.controlling, false);
    controller._onConnectionState('connected');
}
"""
    )


def test_ordinary_answers_are_never_shown_as_commands():
    _run_js(
        "import assert from 'node:assert/strict';\n"
        + _module_source("lib/markdown/parseMarkdown.js")
        + """
const answer = 'Cidade preenchida; vou enviar.\\n\\n' +
    '> Olá, João\\n\\n## Feito\\n---\\n```bash\\nls\\n```';
assert.deepEqual(parseMarkdown(answer), [
    {type: 'paragraph', text: 'Cidade preenchida; vou enviar.'},
    {type: 'paragraph', text: 'Olá, João'},
    {type: 'paragraph', text: '**Feito**'},
    {type: 'code_block', language: 'bash', code: 'ls'},
]);
"""
    )


def test_language_of_the_interface() -> None:
    catalog = EXT_DIR / "locale" / "pt_BR" / "LC_MESSAGES" / "aye.mo"
    _run_js(
        "import assert from 'node:assert/strict';\nimport {readFileSync} from 'node:fs';\n"
        + f"const CATALOG = {str(catalog)!r};\n"
        + """
let system = ['en_US.UTF-8', 'en_US', 'en', 'C'];
const GLib = {
    get_language_names: () => system,
    build_filenamev: parts => parts.join('/'),
};
const Gio = {File: {new_for_path: path => {
    assert.ok(CATALOG.endsWith(path));
    return {load_contents: () => [true, readFileSync(CATALOG)]};
}}};
let choice = 'auto';
const settings = {get_string: key => {
    assert.equal(key, 'interface-language');
    return choice;
}};
const load = () => loadLanguage(settings, 'gnome-extension');
assert.equal(load(), 'en');
assert.equal(_('Approve'), 'Approve');
choice = 'pt';
assert.equal(load(), 'pt');
assert.equal(_('Approve'), 'Aprovar');
assert.equal(_('Not in the catalog'), 'Not in the catalog');
assert.equal(fill(_('Using {provider}'), {provider: '$& X'}), 'Usando $& X');
choice = 'en'; // Portuguese must not stay from before.
system = ['pt_BR.UTF-8', 'pt_BR', 'pt', 'C'];
assert.equal(load(), 'en');
assert.equal(_('Approve'), 'Approve');
choice = 'auto';
assert.equal(load(), 'pt');
system = ['ja_JP.UTF-8', 'ja_JP', 'ja', 'C'];
assert.equal(load(), 'en');
"""
    )


def test_typed_answer_is_judged_by_the_backend() -> None:
    _run_js(
        "import assert from 'node:assert/strict';\n"
        + """
let callback;
const GLib = {timeout_add: (_p, _ms, fn) => {callback = fn; return 1;}, source_remove: () => {}};
"""
        + _module_source("lib/state.js")
        + _module_source("lib/controller.js")
        + """
const controller = new Controller(null);
const sent = [];
const popup = [];
controller.setLanguage('pt');
controller._connection = {send: payload => { sent.push(payload); return true; }};
controller.setPopupHandler({open: () => popup.push('open'), close: () => popup.push('close')});
controller._onConnectionState('connected');
assert.deepEqual(sent[0], {type: 'set_interface_language', language: 'pt'});
const ask = (tool, rest = {}) => {
    controller._onBackendEvent({type: 'state', state: 'approval_required'});
    controller._onBackendEvent({type: 'tool_approval_required', tool, ...rest});
    sent.length = popup.length = 0;
};
ask('run_command');
assert.equal(controller.submitPrompt(' talvez '), true);
assert.deepEqual(sent, [{type: 'answer_approval', text: 'talvez'}]);
assert.equal(controller.state.pendingApproval.tool, 'run_command'); // Still asking.
assert.equal(controller.state.messages.length, 0);

ask('mouse'); // The popup must be gone before a click can happen.
controller.submitPrompt('sim');
assert.deepEqual([sent, popup], [[], ['close']]);
callback();
assert.deepEqual(sent, [{type: 'answer_approval', text: 'sim'}]);
controller._onBackendEvent({type: 'state', state: 'approval_required', message: 'Unclear'});
assert.deepEqual(popup, ['close', 'open']);

for (const [tool, rest] of [['run_command', {blocked: true}], ['wait_for_user', {}]]) {
    ask(tool, rest);
    assert.equal(controller.submitPrompt('sim'), false);
    assert.deepEqual(sent, []);
}
"""
    )
