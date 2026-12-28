// Unified client controller for Aye GNOME extension

import GLib from 'gi://GLib';
import St from 'gi://St';

import {BackendService} from './backendService.js';
import {Connection} from './connection.js';
import {_} from './i18n.js';
import {State} from './state.js';

const MAX_WAVEFORM_BARS = 14;
const DESKTOP_TOOLS = ['screen', 'mouse', 'keyboard', 'controls'];
const WAIT_TOOL = 'wait_for_user';

// Ends the text being written, so that the next one starts a new entry.
function closeText(messages) {
    return messages.map(message => message.streaming ? {...message, streaming: false} : message);
}

// The full answer repeats what was already shown between the steps of this request.
function lastPart(messages, answer) {
    const start = messages.findLastIndex(message => message.role === 'user') + 1;
    let rest = answer.trim();
    for (const {role, text} of messages.slice(start)) {
        if (role === 'assistant' && rest.startsWith(text.trim()))
            rest = rest.slice(text.trim().length).trim();
    }
    return rest;
}

export const Controller = class Controller {
    constructor(settings, soundFeedback = null, notifications = null) {
        this._settings = settings;
        this._sound = soundFeedback;
        this._notifications = notifications;
        this._listeners = new Set();
        this._popupHandler = null;
        this._connection = null;
        this._toastTimer = null;
        this._captureTimer = null;
        this._approvalTimer = null;
        this._reopenIfUnclear = false; // After a typed answer to a desktop question
        this._approvalGeneration = 0;
        this._answering = false;

        this.state = {
            status: State.DISCONNECTED,
            statusMessage: '',
            connectionState: 'disconnected',
            needsSetup: false,
            config: null,
            capabilities: {voice: true, screen: true, ocr: false},
            messages: [],          // {role: 'user'|'assistant'|'tool', text, streaming?, tool?, summary?, success?, output?}
            pendingApproval: null, // {tool, summary, command, risk, detail, blocked}
            attachedScreen: null,  // {contextId, imagePath, width, height}
            waveform: new Array(MAX_WAVEFORM_BARS).fill(0),
            speaking: false,
            voice: false,
            desktop: false,
            controlling: false, // Using the mouse and keyboard in this request
            waitingFor: '',     // What the user was asked to do themselves
            paused: false,      // Held because the user moved the mouse
            error: '',
            toast: '',
        };
    }

    onUpdate(fn) {
        this._listeners.add(fn);
    }

    offUpdate(fn) {
        this._listeners.delete(fn);
    }

    setWindowsHandler(handler) {
        this._windows = handler;
    }

    // True while a step is moving the pointer or typing.
    get desktopBusy() {
        return this.state.messages.some(m => m.running && DESKTOP_TOOLS.includes(m.tool));
    }

    // A question that a typed yes or no can answer.
    get canAnswerInWriting() {
        const {pendingApproval} = this.state;
        return !!pendingApproval && !pendingApproval.blocked && pendingApproval.tool !== WAIT_TOOL;
    }

    pause() {
        this._send({type: 'pause'});
    }

    resume() {
        this._setState({paused: false});
        this._send({type: 'resume'});
    }

    setLanguage(language) {
        this._language = language;
        this._send({type: 'set_interface_language', language});
    }

    setPopupHandler(handler) {
        this._popupHandler = handler;
    }

    _notify() {
        for (const fn of this._listeners) {
            try {
                fn(this.state);
            } catch (e) {
                log(`[aye] listener error: ${e}`);
            }
        }
    }

    _setState(patch) {
        Object.assign(this.state, patch);
        const {status, desktop, pendingApproval} = this.state;
        // The indicator must never outlive the desktop session.
        if (!desktop || [State.IDLE, State.LISTENING, State.DISCONNECTED].includes(status))
            this.state.controlling = false;
        this.state.waitingFor = pendingApproval?.tool === WAIT_TOOL ? pendingApproval.summary : '';
        this._notify();
    }

    _send(payload) {
        if (!this._connection)
            return false;
        return this._connection.send(payload);
    }

    // ── Backend connection ────────────────────────────────────

    async startBackend() {
        this._setState({status: State.BACKEND_STARTING, statusMessage: _('Starting backend…'), error: ''});
        try {
            const active = await BackendService.isActive();
            if (!active.ok)
                await BackendService.start();
        } catch (e) {
            log(`[aye] backend autostart error: ${e}`);
        }
        this.connect();
    }

    connect() {
        if (this._connection)
            this._connection.disconnect();

        const port = this._settings?.get_int('backend-port') || 8765;
        this._connection = new Connection('127.0.0.1', port);
        this._connection.onEvent((type, data) => {
            if (type === 'state')
                this._onConnectionState(data);
            else if (type === 'event')
                this._onBackendEvent(data);
        });
        this._connection.connect();
    }

    _onConnectionState(connState) {
        if (connState === 'connected') {
            this._setState({
                connectionState: 'connected',
                status: State.IDLE,
                statusMessage: '',
                error: '',
            });
            if (this._language)
                this.setLanguage(this._language);
            this._send({type: 'get_settings'});
        } else if (connState === 'disconnected') {
            this._clearApprovalDispatch();
            this._setState({
                connectionState: 'disconnected',
                status: State.DISCONNECTED,
                statusMessage: _('Backend offline'),
                voice: false,
                desktop: false,
                paused: false,
                pendingApproval: null,
            });
        } else {
            this._setState({connectionState: connState});
        }
    }

    // ── User actions ──────────────────────────────────────────

    submitPrompt(text) {
        const cleaned = String(text || '').trim();
        if (cleaned && this.canAnswerInWriting)
            return this._answerInWriting(cleaned);
        if (!cleaned || this.state.connectionState !== 'connected' || this.state.status !== State.IDLE)
            return false;

        const screen = this.state.attachedScreen;
        if (!this._send({
            type: 'submit_prompt',
            text: cleaned,
            screen_context_id: screen ? screen.contextId : null,
        }))
            return false;
        this._clearApprovalDispatch();
        const messages = [...this.state.messages, {role: 'user', text: cleaned}];
        this._setState({
            messages,
            attachedScreen: null,
            error: '',
            pendingApproval: null,
        });

        return true;
    }

    startRecording() {
        this._startVoice('start_recording');
    }

    startConversation() {
        this._startVoice('start_conversation');
    }

    _startVoice(type) {
        this._setState({
            error: '',
            waveform: new Array(MAX_WAVEFORM_BARS).fill(0),
            speaking: false,
        });
        this._send({type});
    }

    interrupt() {
        this._send({type: 'interrupt'});
    }

    setDesktop(enabled) {
        this._send({type: 'set_desktop', enabled: !!enabled});
    }

    stopRecording() {
        this._send({type: 'stop_recording'});
    }

    cancel() {
        this._answering = false;
        this._clearApprovalDispatch();
        if (this._captureTimer) {
            GLib.source_remove(this._captureTimer);
            this._captureTimer = null;
        }
        this._send({type: 'cancel'});
        this._setState({
            status: this.state.connectionState === 'connected' ? State.IDLE : State.DISCONNECTED,
            statusMessage: '',
            pendingApproval: null,
            voice: false,
            desktop: false,
            paused: false,
            speaking: false,
            attachedScreen: null,
            messages: this.state.messages.map(message => ({...message, streaming: false, running: false})),
        });
    }

    clearConversation() {
        this.cancel();
        this._send({type: 'clear_conversation'});
        this._setState({
            messages: [],
            attachedScreen: null,
            pendingApproval: null,
            error: '',
        });
    }

    captureScreen() {
        if (this.state.connectionState !== 'connected' || this._captureTimer)
            return;
        this._setState({error: ''});
        if (this._popupHandler)
            this._popupHandler.close();
        this._captureTimer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 180, () => {
            this._captureTimer = null;
            this._send({type: 'capture_screen'});
            return false;
        });
    }

    clearAttachedScreen() {
        this._setState({attachedScreen: null});
    }

    approveTool(forTask = false) {
        if (!this.state.pendingApproval || this.state.pendingApproval.blocked)
            return;
        const desktopTool = DESKTOP_TOOLS.includes(this.state.pendingApproval.tool);
        this._setState({pendingApproval: null});
        this._dispatchApproval({type: 'approve_tool', ...forTask ? {for_task: true} : {}}, desktopTool);
    }

    // The backend decides if the text is a clear yes or no. The question stays until then.
    _answerInWriting(text) {
        const desktopTool = DESKTOP_TOOLS.includes(this.state.pendingApproval.tool);
        this._reopenIfUnclear = desktopTool;
        this._dispatchApproval({type: 'answer_approval', text}, desktopTool);
        return true;
    }

    _dispatchApproval(payload, desktopTool) {
        this._clearApprovalDispatch();
        if (desktopTool) {
            this._popupHandler?.close();
            const generation = this._approvalGeneration;
            this._approvalTimer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 200, () => {
                if (generation !== this._approvalGeneration)
                    return false;
                this._approvalTimer = null;
                this._send(payload);
                return false;
            });
        } else {
            this._send(payload);
        }
    }

    _clearApprovalDispatch() {
        this._approvalGeneration++;
        if (this._approvalTimer) {
            GLib.source_remove(this._approvalTimer);
            this._approvalTimer = null;
        }
    }

    denyTool() {
        this._clearApprovalDispatch();
        this._setState({pendingApproval: null});
        this._send({type: 'deny_tool'});
    }

    runCommandDirect(command) {
        const cmd = String(command || '').trim();
        if (!cmd)
            return;
        this._send({type: 'run_command_direct', command: cmd});
    }

    explainCommand(command) {
        const cmd = String(command || '').trim();
        if (!cmd)
            return;
        this.submitPrompt(`Explain this shell command briefly:\n\`\`\`bash\n${cmd}\n\`\`\``);
    }

    saveQuickSetup({provider, model, apiKey, baseUrl = ''}) {
        const llm = {provider, model};
        if (apiKey)
            llm.api_key = apiKey;
        if (baseUrl)
            llm.base_url = baseUrl;
        this._send({type: 'update_settings', patch: {llm}});
    }

    copyText(text, feedback = _('Copied')) {
        try {
            St.Clipboard.get_default().set_text(St.ClipboardType.CLIPBOARD, String(text || ''));
            this.showToast(feedback);
        } catch (e) {
            log(`[aye] clipboard error: ${e}`);
        }
    }

    showToast(message) {
        if (this._toastTimer) {
            GLib.source_remove(this._toastTimer);
            this._toastTimer = null;
        }
        this._setState({toast: String(message || '')});
        if (message) {
            this._toastTimer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 1800, () => {
                this._toastTimer = null;
                this._setState({toast: ''});
                return false;
            });
        }
    }

    // ── Backend event handling ────────────────────────────────

    _onBackendEvent(event) {
        if (!event || typeof event.type !== 'string')
            return;

        switch (event.type) {
        case 'session':
            this._setState({
                voice: !!event.voice,
                desktop: !!event.desktop,
                paused: !!event.paused,
            });
            break;
        case 'state':
            this._handleStateEvent(event);
            if (this._reopenIfUnclear && event.state === 'approval_required')
                this._popupHandler?.open();
            this._reopenIfUnclear = false;
            break;

        case 'audio_level': {
            const bars = this.state.waveform.slice(1);
            const norm = Math.min(1, Math.max(0, (event.rms || 0) * 14));
            bars.push(norm);
            this._setState({waveform: bars, speaking: !!event.speaking});
            break;
        }

        case 'transcript': {
            const text = String(event.text || '').trim();
            if (text) {
                const messages = [...this.state.messages, {role: 'user', text}];
                this._setState({messages});
            }
            break;
        }

        case 'tool_started': {
            // An open popup would cover the target and take keyboard focus.
            if (DESKTOP_TOOLS.includes(event.tool))
                this._popupHandler?.close();
            // Text that comes after this step goes below it.
            const messages = [
                ...closeText(this.state.messages),
                {
                    role: 'tool',
                    tool: event.tool,
                    summary: event.summary || event.tool,
                    running: true,
                    success: true,
                    output: '',
                },
            ];
            this._setState({
                messages,
                controlling: this.state.controlling || DESKTOP_TOOLS.includes(event.tool),
            });
            break;
        }

        case 'tool_finished': {
            const messages = [...this.state.messages];
            let updated = false;
            for (let i = messages.length - 1; i >= 0; i--) {
                if (messages[i].role === 'tool' && messages[i].running && messages[i].tool === event.tool) {
                    messages[i] = {
                        ...messages[i],
                        running: false,
                        success: !!event.success,
                        summary: event.summary || messages[i].summary,
                        output: event.output || '',
                    };
                    updated = true;
                    break;
                }
            }
            if (!updated) {
                messages.push({
                    role: 'tool',
                    tool: event.tool,
                    summary: event.summary || event.tool,
                    running: false,
                    success: !!event.success,
                    output: event.output || '',
                });
            }
            this._setState({messages});
            break;
        }

        case 'tool_approval_required':
            this._clearApprovalDispatch();
            this._setState({
                pendingApproval: {
                    tool: event.tool,
                    summary: event.summary || event.command,
                    command: event.command || '',
                    risk: event.risk || 'medium',
                    detail: event.detail || '',
                    blocked: !!event.blocked,
                    taskScope: !!event.task_scope,
                },
            });
            // While the user does a step, the popup would cover the page and take the keyboard.
            if (event.tool === WAIT_TOOL)
                this._popupHandler?.close();
            else
                this._popupHandler?.open();
            break;

        case 'answer_start': {
            this._answering = true;
            this._setState({messages: closeText(this.state.messages), pendingApproval: null});
            break;
        }

        case 'answer_delta': {
            if (!this._answering)
                break;
            const messages = [...this.state.messages];
            const index = messages.findLastIndex(message => message.streaming);
            if (index >= 0) {
                const last = messages[index];
                messages[index] = {...last, text: `${last.text}${event.delta || ''}`};
            } else {
                const text = String(event.delta || '').trimStart();
                if (!text)
                    break;
                messages.push({role: 'assistant', text, streaming: true});
            }
            this._setState({messages});
            break;
        }

        case 'windows_request':
            if (event.action === 'screenshot')
                this._popupHandler?.close();
            Promise.resolve(this._windows?.(event.action, event.window, event.text) ?? 'Error: unavailable')
                .then(result => this._send({type: 'windows_reply', id: event.id, result}));
            break;

        case 'answer_done': {
            this._clearApprovalDispatch();
            this._answering = false;
            let messages = closeText(this.state.messages);
            let finalText = messages.at(-1)?.role === 'assistant' ? messages.at(-1).text : '';
            if (event.text !== undefined) {
                messages = this.state.messages.filter(message => !message.streaming);
                finalText = lastPart(messages, String(event.text));
                if (finalText)
                    messages.push({role: 'assistant', text: finalText, streaming: false});
            }
            this._setState({messages, pendingApproval: null, controlling: false});
            this._popupHandler?.open();
            this._notifications?.notify('Aye', finalText.slice(0, 120));
            break;
        }

        case 'screen_ready':
            this._setState({
                attachedScreen: {
                    contextId: event.context_id,
                    imagePath: event.image_path,
                    width: event.width || 0,
                    height: event.height || 0,
                },
            });
            if (this._popupHandler) {
                this._popupHandler.open();
                this._popupHandler.focusInput();
            }
            break;

        case 'conversation_cleared':
            this._setState({messages: [], pendingApproval: null, attachedScreen: null});
            break;

        case 'settings':
            this._setState({
                config: event.config || null,
                needsSetup: !!(event.config && event.config.needs_setup),
                capabilities: event.capabilities || this.state.capabilities,
            });
            break;

        case 'error':
            this._answering = false;
            this._clearApprovalDispatch();
            this._sound?.playError();
            this._setState({
                messages: closeText(this.state.messages),
                error: String(event.message || _('Unknown error')),
                pendingApproval: null,
            });
            this._popupHandler?.open();
            break;
        }
    }

    _handleStateEvent(event) {
        const prev = this.state.status;
        const next = event.state || State.IDLE;
        if (next === State.LISTENING && prev !== State.LISTENING)
            this._sound?.playRecordingStarted();
        else if (prev === State.LISTENING && next !== State.LISTENING)
            this._sound?.playRecordingStopped();

        const patch = {
            status: next,
            statusMessage: event.message || '',
        };
        if (next === State.IDLE)
            patch.pendingApproval = null;
        this._setState(patch);
    }

    destroy() {
        this._clearApprovalDispatch();
        this._send({type: 'cancel'});
        if (this._captureTimer) {
            GLib.source_remove(this._captureTimer);
            this._captureTimer = null;
        }
        if (this._toastTimer) {
            GLib.source_remove(this._toastTimer);
            this._toastTimer = null;
        }
        if (this._connection) {
            this._connection.disconnect();
            this._connection = null;
        }
        this._listeners.clear();
    }
};
