// Minimal, unified GNOME Shell popover UI for vox2ai

import Clutter from 'gi://Clutter';
import GObject from 'gi://GObject';
import Pango from 'gi://Pango';
import St from 'gi://St';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';

import {State} from '../state.js';
import {renderMarkdown} from './markdownView.js';
import {ScrollableAnswerArea} from './scrollableAnswer.js';
import {ThinkingIndicator} from './thinkingIndicator.js';

function vbox(spacing = 0, styleClass = '') {
    return new St.Widget({
        layout_manager: new Clutter.BoxLayout({
            orientation: Clutter.Orientation.VERTICAL,
            spacing,
        }),
        style_class: styleClass,
        x_expand: true,
    });
}

function hbox(spacing = 0, styleClass = '') {
    return new St.Widget({
        layout_manager: new Clutter.BoxLayout({spacing}),
        style_class: styleClass,
        x_expand: true,
    });
}

function makeButton(label, styleClass, onClick) {
    const btn = new St.Button({
        label,
        style_class: styleClass,
        can_focus: true,
        reactive: true,
        track_hover: true,
    });
    btn.connect('clicked', () => onClick());
    return btn;
}

function wrapLabel(text, styleClass) {
    const label = new St.Label({text, style_class: styleClass});
    label.clutter_text.set_line_wrap(true);
    label.clutter_text.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR);
    label.clutter_text.set_ellipsize(Pango.EllipsizeMode.NONE);
    label.x_expand = true;
    return label;
}

export const AssistantWidget = class AssistantWidget extends PopupMenu.PopupBaseMenuItem {
    static { GObject.registerClass(this); }

    _init(controller, onOpenPrefs, onClosePopup) {
        super._init({
            reactive: false,
            can_focus: false,
            style_class: 'vox2ai-item',
        });

        this._controller = controller;
        this._onOpenPrefs = onOpenPrefs;
        this._onClosePopup = onClosePopup;
        this._thinkingIndicator = null;
        this._setupProvider = 'codex';

        this._shell = vbox(4, 'vox2ai-shell');
        this.add_child(this._shell);

        this._buildHeader();
        this._buildBody();
        this._buildComposer();

        this._onUpdate = (state) => this._render(state);
        controller.onUpdate(this._onUpdate);
        this._render(controller.state);
    }

    // ── Header ────────────────────────────────────────────────

    _buildHeader() {
        const header = hbox(6, 'vox2ai-header');

        this._titleLabel = new St.Label({
            text: 'vox2ai',
            style_class: 'vox2ai-pill-label',
            y_align: Clutter.ActorAlign.CENTER,
        });
        header.add_child(this._titleLabel);

        this._statusBadge = new St.Label({
            text: '',
            style_class: 'vox2ai-detail',
            y_align: Clutter.ActorAlign.CENTER,
        });
        header.add_child(this._statusBadge);

        header.add_child(new St.Widget({x_expand: true}));
        this._stopBtn = makeButton('Stop', 'vox2ai-button vox2ai-secondary-button', () => {
            this._controller.cancel();
        });
        this._stopBtn.accessible_name = 'Stop task, voice, and desktop access (Ctrl+Shift+Esc)';
        header.add_child(this._stopBtn);

        const clearBtn = makeButton('New', 'vox2ai-utility-button', () => {
            this._controller.clearConversation();
            this.focusInput();
        });
        header.add_child(clearBtn);

        const prefsBtn = makeButton('Settings', 'vox2ai-utility-button', () => {
            this._onClosePopup?.();
            this._onOpenPrefs?.();
        });
        header.add_child(prefsBtn);

        this._shell.add_child(header);
    }

    // ── Main Content ──────────────────────────────────────────

    _buildBody() {
        this._body = vbox(6, 'vox2ai-content');
        this._shell.add_child(this._body);

        this._scrollArea = new ScrollableAnswerArea();
        this._body.add_child(this._scrollArea.actor);

        this._setupBox = vbox(8, 'vox2ai-approval');
        this._setupBox.visible = false;
        this._buildQuickSetup(this._setupBox);
        this._body.add_child(this._setupBox);

        this._approvalBox = vbox(6, 'vox2ai-approval');
        this._approvalBox.visible = false;
        this._body.add_child(this._approvalBox);

        this._recordingBox = vbox(6, 'vox2ai-state-box');
        this._recordingBox.visible = false;
        this._buildRecordingBox(this._recordingBox);
        this._body.add_child(this._recordingBox);

        this._screenChip = hbox(6, 'vox2ai-screen-attachment');
        this._screenChip.visible = false;
        this._body.add_child(this._screenChip);

        this._errorLabel = wrapLabel('', 'vox2ai-error');
        this._errorLabel.visible = false;
        this._body.add_child(this._errorLabel);

        this._toastLabel = new St.Label({text: '', style_class: 'vox2ai-copy-feedback'});
        this._toastLabel.visible = false;
        this._body.add_child(this._toastLabel);
    }

    _buildQuickSetup(container) {
        container.add_child(wrapLabel('Quick Setup', 'vox2ai-pill-label'));
        container.add_child(wrapLabel(
            'Use your ChatGPT sign-in: run “codex login” once. No API key or model needed.',
            'vox2ai-hint',
        ));

        const providerRow = hbox(6);
        this._providerButtons = {};
        for (const [id, label] of [['codex', 'ChatGPT'], ['openai', 'OpenAI'], ['openrouter', 'OpenRouter'], ['ollama', 'Ollama']]) {
            const btn = makeButton(label, 'vox2ai-button vox2ai-secondary-button', () => {
                this._selectSetupProvider(id);
            });
            this._providerButtons[id] = btn;
            providerRow.add_child(btn);
        }
        container.add_child(providerRow);

        this._setupKeyEntry = new St.Entry({
            hint_text: 'Paste API key (sk-...)',
            style_class: 'vox2ai-entry',
            can_focus: true,
            x_expand: true,
        });
        container.add_child(this._setupKeyEntry);
        this._setupKeyEntry.clutter_text.set_password_char('●');

        this._setupModelEntry = new St.Entry({
            text: 'gpt-4.1-mini',
            hint_text: 'Model name',
            style_class: 'vox2ai-entry',
            can_focus: true,
            x_expand: true,
        });
        container.add_child(this._setupModelEntry);

        const saveBtn = makeButton('Save & Start', 'vox2ai-button vox2ai-primary-button', () => {
            const key = this._setupKeyEntry.get_text().trim();
            const model = this._setupModelEntry.get_text().trim();
            if (!['codex', 'ollama'].includes(this._setupProvider) && !key) {
                this._controller.showToast('Paste an API key first');
                return;
            }
            this._controller.saveQuickSetup({
                provider: this._setupProvider,
                model: this._setupProvider === 'codex' ? '' : model || (this._setupProvider === 'ollama' ? 'llama3.2' : 'gpt-4.1-mini'),
                apiKey: this._setupProvider === 'codex' ? '' : key,
            });
            this._setupKeyEntry.set_text('');
        });
        container.add_child(saveBtn);

        this._selectSetupProvider('codex');
    }

    _selectSetupProvider(providerId) {
        this._setupProvider = providerId;
        for (const [id, btn] of Object.entries(this._providerButtons)) {
            btn.style_class = id === providerId
                ? 'vox2ai-button vox2ai-primary-button'
                : 'vox2ai-button vox2ai-secondary-button';
        }
        this._setupModelEntry.visible = providerId !== 'codex';
        if (providerId === 'codex') {
            this._setupKeyEntry.visible = false;
            this._setupModelEntry.set_text('');
        } else if (providerId === 'ollama') {
            this._setupKeyEntry.visible = false;
            this._setupModelEntry.set_text('llama3.2');
        } else if (providerId === 'openrouter') {
            this._setupKeyEntry.visible = true;
            this._setupKeyEntry.set_hint_text('Paste OpenRouter API key');
            this._setupModelEntry.set_text('openai/gpt-4.1-mini');
        } else {
            this._setupKeyEntry.visible = true;
            this._setupKeyEntry.set_hint_text('Paste OpenAI API key (sk-...)');
            this._setupModelEntry.set_text('gpt-4.1-mini');
        }
    }

    _buildRecordingBox(container) {
        this._waveformBox = hbox(4, 'vox2ai-waveform');
        this._waveformBars = [];
        for (let i = 0; i < 14; i++) {
            const bar = new St.Widget({
                style_class: 'vox2ai-waveform-bar',
                y_align: Clutter.ActorAlign.CENTER,
                height: 4,
            });
            this._waveformBars.push(bar);
            this._waveformBox.add_child(bar);
        }
        container.add_child(this._waveformBox);

        const row = hbox(6);
        this._listeningLabel = new St.Label({
            text: 'Listening… (Ctrl+Space to send)',
            style_class: 'vox2ai-listening-label',
            x_expand: true,
            y_align: Clutter.ActorAlign.CENTER,
        });
        row.add_child(this._listeningLabel);
        row.add_child(makeButton('Send', 'vox2ai-button vox2ai-primary-button', () => {
            this._controller.stopRecording();
        }));
        row.add_child(makeButton('Cancel', 'vox2ai-button vox2ai-secondary-button', () => {
            this._controller.cancel();
        }));
        container.add_child(row);
    }

    // ── Bottom Composer ───────────────────────────────────────

    _buildComposer() {
        const sessionRow = hbox(6);
        this._desktopBtn = makeButton('Desktop: off', 'vox2ai-button vox2ai-secondary-button', () => {
            this._controller.setDesktop(!this._controller.state.desktop);
        });
        this._desktopBtn.accessible_name = 'Allow desktop viewing and control for this session';
        sessionRow.add_child(this._desktopBtn);
        this._handsfreeBtn = makeButton('Handsfree', 'vox2ai-button vox2ai-secondary-button', () => {
            if (this._controller.state.voice)
                this._controller.cancel();
            else
                this._controller.startConversation();
        });
        sessionRow.add_child(this._handsfreeBtn);
        this._interruptBtn = makeButton('Interrupt & listen', 'vox2ai-button vox2ai-secondary-button', () => {
            this._controller.interrupt();
        });
        sessionRow.add_child(this._interruptBtn);
        this._shell.add_child(sessionRow);
        this._shell.add_child(wrapLabel(
            'Desktop access allows screen and input actions. A screenshot attachment does not enable control. Stop revokes access.',
            'vox2ai-hint',
        ));
        const composer = hbox(4, 'vox2ai-composer');
        const inputWrap = hbox(4, 'vox2ai-input-container');

        this._entry = new St.Entry({
            hint_text: 'Ask anything or run a PC task…',
            style_class: 'vox2ai-prompt-input',
            can_focus: true,
            x_expand: true,
        });
        this._entry.clutter_text.connect('activate', () => this._submitEntry());
        inputWrap.add_child(this._entry);

        this._cameraBtn = new St.Button({
            style_class: 'vox2ai-camera-btn',
            can_focus: true,
            reactive: true,
            track_hover: true,
            child: new St.Icon({
                icon_name: 'camera-photo-symbolic',
                style_class: 'vox2ai-composer-btn-icon',
            }),
        });
        this._cameraBtn.connect('clicked', () => this._controller.captureScreen());
        this._cameraBtn.accessible_name = 'Attach a screenshot';
        inputWrap.add_child(this._cameraBtn);

        this._micBtn = new St.Button({
            style_class: 'vox2ai-record-btn',
            can_focus: true,
            reactive: true,
            track_hover: true,
            child: new St.Widget({style_class: 'vox2ai-red-dot'}),
        });
        this._micBtn.connect('clicked', () => {
            if (this._controller.state.status === State.SPEAKING)
                this._controller.interrupt();
            else if (this._controller.state.voice)
                this._controller.cancel();
            else if (this._controller.state.status === State.LISTENING)
                this._controller.stopRecording();
            else
                this._controller.startRecording();
        });
        inputWrap.add_child(this._micBtn);

        this._sendBtn = new St.Button({
            style_class: 'vox2ai-inline-send',
            can_focus: true,
            reactive: true,
            track_hover: true,
            child: new St.Icon({
                icon_name: 'mail-send-symbolic',
                style_class: 'vox2ai-composer-btn-icon',
            }),
        });
        this._sendBtn.connect('clicked', () => this._submitEntry());
        this._sendBtn.accessible_name = 'Send message';
        inputWrap.add_child(this._sendBtn);

        composer.add_child(inputWrap);
        this._shell.add_child(composer);
    }

    _submitEntry() {
        const text = this._entry.get_text().trim();
        if (!text)
            return;
        if (this._controller.submitPrompt(text))
            this._entry.set_text('');
    }

    focusInput() {
        try {
            if (this._setupBox.visible && this._setupKeyEntry.visible)
                this._setupKeyEntry.grab_key_focus();
            else
                this._entry.grab_key_focus();
        } catch (_e) {}
    }

    // ── Render ────────────────────────────────────────────────

    _render(state) {
        this._statusBadge.set_text(this._statusText(state));
        const connected = state.connectionState === 'connected';
        this._stopBtn.reactive = connected;
        const idle = state.status === State.IDLE;
        this._desktopBtn.reactive = connected && (idle || state.desktop);
        this._desktopBtn.set_label(state.desktop ? 'Desktop: on' : 'Desktop: off');
        this._desktopBtn.set_checked(state.desktop);
        this._interruptBtn.visible = state.status === State.SPEAKING;
        this._handsfreeBtn.visible = !!state.capabilities?.tts;
        const live = {gemini_live: 'Gemini Live', openai_realtime: 'OpenAI Realtime'}[state.config?.voice?.mode];
        this._handsfreeBtn.reactive = connected && (idle || state.voice) && (!!live || !state.needsSetup) && !!state.capabilities?.voice;
        this._handsfreeBtn.set_label(state.voice ? 'End handsfree' : live || 'Handsfree');
        this._cameraBtn.visible = !!state.capabilities?.screen;
        this._cameraBtn.reactive = connected && idle;
        this._micBtn.reactive = connected && !state.needsSetup && !!state.capabilities?.voice;
        this._micBtn.accessible_name = state.voice ? 'End voice conversation' : 'Dictate one message';
        this._sendBtn.reactive = connected && idle && !state.needsSetup;

        // First-run inline setup
        const showSetup = state.connectionState === 'connected' && state.needsSetup;
        this._setupBox.visible = showSetup;

        // Recording waveform
        const isListening = state.status === State.LISTENING;
        this._recordingBox.visible = isListening;
        if (isListening) {
            for (let i = 0; i < this._waveformBars.length; i++) {
                const v = state.waveform[i] || 0;
                this._waveformBars[i].height = Math.max(4, Math.round(4 + v * 24));
            }
            this._listeningLabel.set_text(
                state.speaking ? 'Hearing you…' : state.voice
                    ? 'Listening handsfree… pause to send'
                    : 'Dictating… Ctrl+Space to send',
            );
        }

        // Attached screenshot chip
        this._renderScreenChip(state.attachedScreen);

        // Pending tool approval card
        this._renderApproval(state.pendingApproval);

        // Chat timeline
        this._renderTimeline(state);

        // Error & toast
        this._errorLabel.visible = !!state.error;
        this._errorLabel.set_text(state.error || '');
        this._toastLabel.visible = !!state.toast;
        this._toastLabel.set_text(state.toast || '');
    }

    _statusText(state) {
        if (state.status === State.DISCONNECTED)
            return 'offline';
        if (state.status === State.BACKEND_STARTING)
            return 'starting…';
        if (state.status !== State.IDLE)
            return state.status === State.SPEAKING ? 'Speaking…' : state.status.replaceAll('_', ' ');
        if (state.voice)
            return 'Voice on';
        const name = {gemini: 'Gemini', claude: 'Claude', opencode: 'OpenCode Go'}[state.config?.llm?.provider];
        if (name)
            return name;
        if (state.config?.llm?.provider === 'codex')
            return 'ChatGPT';
        if (state.config?.llm?.model)
            return state.config.llm.model;
        return '';
    }

    _renderScreenChip(screen) {
        this._screenChip.destroy_all_children();
        if (!screen) {
            this._screenChip.visible = false;
            return;
        }
        this._screenChip.visible = true;
        const dims = screen.width && screen.height ? ` (${screen.width}×${screen.height})` : '';
        this._screenChip.add_child(new St.Label({
            text: `Screenshot attached${dims}`,
            style_class: 'vox2ai-screen-attachment-title',
            x_expand: true,
            y_align: Clutter.ActorAlign.CENTER,
        }));
        this._screenChip.add_child(makeButton('✕', 'vox2ai-utility-button', () => {
            this._controller.clearAttachedScreen();
        }));
    }

    _renderApproval(approval) {
        if (this._lastApproval === approval)
            return;
        this._lastApproval = approval;
        this._approvalBox.destroy_all_children();
        if (!approval) {
            this._approvalBox.visible = false;
            return;
        }
        this._approvalBox.visible = true;

        const riskClass = approval.risk === 'high'
            ? 'vox2ai-risk vox2ai-risk-high'
            : approval.risk === 'low'
                ? 'vox2ai-risk vox2ai-risk-low'
                : 'vox2ai-risk vox2ai-risk-medium';

        this._approvalBox.add_child(wrapLabel(
            approval.blocked ? 'Blocked by safety policy' : `Approve action (${approval.risk} risk)`,
            riskClass,
        ));
        this._approvalBox.add_child(wrapLabel(approval.command || approval.summary, 'vox2ai-command-text'));
        if (approval.detail)
            this._approvalBox.add_child(wrapLabel(approval.detail, 'vox2ai-detail'));

        const btnRow = hbox(6, 'vox2ai-button-row');
        if (!approval.blocked) {
            btnRow.add_child(makeButton('Approve', 'vox2ai-button vox2ai-primary-button', () => {
                this._controller.approveTool();
            }));
        }
        btnRow.add_child(makeButton(
            approval.blocked ? 'Dismiss' : 'Deny',
            'vox2ai-button vox2ai-secondary-button',
            () => this._controller.denyTool(),
        ));
        this._approvalBox.add_child(btnRow);
    }

    _renderTimeline(state) {
        if (this._timelineMessages === state.messages && this._timelineStatus === state.status &&
            this._timelineSetup === state.needsSetup)
            return;
        const previous = this._timelineMessages;
        const last = state.messages.at(-1);
        const follow = this._scrollArea.isAtBottom();
        this._timelineMessages = state.messages;
        this._timelineStatus = state.status;
        this._timelineSetup = state.needsSetup;
        if (this._streamingLabel && last?.streaming && previous?.length === state.messages.length &&
            state.messages.slice(0, -1).every((message, i) => message === previous[i])) {
            this._streamingLabel.set_text(last.text || '');
            if (follow)
                this._scrollArea.scrollToBottom();
            return;
        }
        this._streamingLabel = null;
        if (this._thinkingIndicator) {
            this._thinkingIndicator.destroy();
            this._thinkingIndicator = null;
        }

        const content = this._scrollArea.content;
        content.destroy_all_children();

        if (state.status === State.DISCONNECTED) {
            const box = vbox(6);
            box.add_child(wrapLabel('Backend service is not running.', 'vox2ai-hint'));
            box.add_child(makeButton('Start Backend', 'vox2ai-button vox2ai-primary-button', () => {
                this._controller.startBackend();
            }));
            content.add_child(box);
            return;
        }

        if (state.messages.length === 0 && !state.needsSetup && state.status === State.IDLE) {
            content.add_child(wrapLabel(
                'Press Ctrl+Space to speak, or type a question or PC task below.',
                'vox2ai-hint',
            ));
            return;
        }

        for (const msg of state.messages) {
            if (msg.role === 'user') {
                content.add_child(wrapLabel(msg.text, 'vox2ai-message-user'));
            } else if (msg.role === 'tool') {
                const icon = msg.running ? '⋯' : msg.success ? '✓' : '✗';
                const card = vbox(3, 'vox2ai-command-result');
                card.add_child(wrapLabel(`${icon} ${msg.summary}`, 'vox2ai-detail'));
                if (!msg.running && msg.output)
                    card.add_child(wrapLabel(msg.output.slice(0, 300), 'vox2ai-command-output'));
                content.add_child(card);
            } else if (msg.role === 'assistant') {
                const box = vbox(4, 'vox2ai-markdown-view');
                if (msg.streaming) {
                    this._streamingLabel = wrapLabel(msg.text || '', 'vox2ai-message-assistant');
                    box.add_child(this._streamingLabel);
                } else renderMarkdown(box, msg.text || '', {
                    onCopy: (txt, fb) => this._controller.copyText(txt, fb),
                    onExplainCommand: (cmd) => this._controller.explainCommand(cmd),
                    onRunCommand: (cmd) => this._controller.runCommandDirect(cmd),
                });
                content.add_child(box);
            }
        }

        if (state.status === State.TRANSCRIBING || state.status === State.THINKING) {
            const label = state.status === State.TRANSCRIBING ? 'Transcribing' : 'Thinking';
            this._thinkingIndicator = new ThinkingIndicator({label});
            this._thinkingIndicator.start();
            const row = hbox(6);
            row.add_child(this._thinkingIndicator.actor);
            row.add_child(new St.Widget({x_expand: true}));
            row.add_child(makeButton('Stop', 'vox2ai-button vox2ai-secondary-button', () => {
                this._controller.cancel();
            }));
            content.add_child(row);
        }

        if (follow)
            this._scrollArea.scrollToBottom();
    }

    destroy() {
        if (this._thinkingIndicator) {
            this._thinkingIndicator.destroy();
            this._thinkingIndicator = null;
        }
        if (this._controller && this._onUpdate) {
            this._controller.offUpdate(this._onUpdate);
            this._onUpdate = null;
        }
        this._scrollArea?.destroy();
        super.destroy();
    }
};
