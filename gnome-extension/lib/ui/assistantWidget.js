// Minimal, unified GNOME Shell popover UI for Aye

import Clutter from 'gi://Clutter';
import GObject from 'gi://GObject';
import Pango from 'gi://Pango';
import St from 'gi://St';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';

import {_, N_} from '../i18n.js';
import {State} from '../state.js';
import {renderMarkdown} from './markdownView.js';
import {ScrollableAnswerArea} from './scrollableAnswer.js';
import {ThinkingIndicator} from './thinkingIndicator.js';

const STATUS_TEXT = {
    [State.LISTENING]: N_('Listening…'),
    [State.TRANSCRIBING]: N_('Transcribing…'),
    [State.THINKING]: N_('Thinking…'),
    [State.ANSWERING]: N_('Answering…'),
    [State.SPEAKING]: N_('Speaking…'),
    [State.APPROVAL_REQUIRED]: N_('Needs approval'),
    [State.ERROR]: N_('Error'),
};

const RISK_TEXT = {
    low: N_('Approve action (low risk)'),
    medium: N_('Approve action (medium risk)'),
    high: N_('Approve action (high risk)'),
};

const STEP_ICONS = {
    read_file: 'document-open-symbolic',
    write_file: 'document-edit-symbolic',
    clipboard: 'edit-paste-symbolic',
    open_target: 'window-new-symbolic',
    windows: 'focus-windows-symbolic',
    remember: 'user-bookmarks-symbolic',
    remind: 'alarm-symbolic',
    screen: 'camera-photo-symbolic',
    controls: 'view-list-symbolic',
    mouse: 'input-mouse-symbolic',
    keyboard: 'input-keyboard-symbolic',
    wait_for_user: 'avatar-default-symbolic',
};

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

function makeIconButton(iconName, styleClass, name, onClick) {
    const btn = new St.Button({
        style_class: `aye-icon-button ${styleClass}`.trim(),
        can_focus: true,
        reactive: true,
        track_hover: true,
        y_align: Clutter.ActorAlign.CENTER,
        accessible_name: name,
        child: new St.Icon({icon_name: iconName, icon_size: 16}),
    });
    btn.connect('clicked', () => onClick());
    return btn;
}

function makeToggle(iconName, text, onClick) {
    const btn = makeButton('', 'aye-toggle', onClick);
    const box = new St.BoxLayout({style_class: 'aye-toggle-box'});
    const label = new St.Label({text, y_align: Clutter.ActorAlign.CENTER});
    box.add_child(new St.Icon({icon_name: iconName, icon_size: 14, y_align: Clutter.ActorAlign.CENTER}));
    box.add_child(label);
    btn.set_child(box);
    btn.setText = (value) => {
        label.set_text(value);
        btn.accessible_name = value;
    };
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
            style_class: 'aye-item',
        });

        this._controller = controller;
        this._onOpenPrefs = onOpenPrefs;
        this._onClosePopup = onClosePopup;
        this._thinkingIndicator = null;
        this._setupProvider = 'codex';
        this._openSteps = new WeakSet(); // Steps whose details the user opened

        this._shell = vbox(12, 'aye-shell');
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
        const header = hbox(8, 'aye-header');

        this._titleLabel = new St.Label({
            text: 'Aye',
            style_class: 'aye-title',
            y_align: Clutter.ActorAlign.CENTER,
        });
        header.add_child(this._titleLabel);

        this._statusBadge = new St.Label({
            text: '',
            style_class: 'aye-status',
            y_align: Clutter.ActorAlign.CENTER,
        });
        header.add_child(this._statusBadge);

        header.add_child(new St.Widget({x_expand: true}));
        this._stopBtn = makeButton(_('Stop'), 'aye-button aye-secondary-button', () => {
            this._controller.cancel();
        });
        this._stopBtn.y_align = Clutter.ActorAlign.CENTER;
        this._stopBtn.accessible_name = _('Stop task, voice, and desktop access (Ctrl+Shift+Esc)');
        header.add_child(this._stopBtn);

        const clearBtn = makeIconButton('list-add-symbolic', '', _('New conversation'), () => {
            this._controller.clearConversation();
            this.focusInput();
        });
        header.add_child(clearBtn);

        const prefsBtn = makeIconButton('emblem-system-symbolic', '', _('Settings'), () => {
            this._onClosePopup?.();
            this._onOpenPrefs?.();
        });
        header.add_child(prefsBtn);

        this._shell.add_child(header);
    }

    // ── Main Content ──────────────────────────────────────────

    _buildBody() {
        this._body = vbox(10);
        this._shell.add_child(this._body);

        this._scrollArea = new ScrollableAnswerArea();
        this._body.add_child(this._scrollArea.actor);

        this._setupBox = vbox(8, 'aye-approval');
        this._setupBox.visible = false;
        this._buildQuickSetup(this._setupBox);
        this._body.add_child(this._setupBox);

        this._approvalBox = vbox(6, 'aye-approval');
        this._approvalBox.visible = false;
        this._body.add_child(this._approvalBox);
        this._approvalHint = wrapLabel('', 'aye-hint');
        this._approvalHint.visible = false;
        this._body.add_child(this._approvalHint);

        this._recordingBox = vbox(6, 'aye-state-box');
        this._recordingBox.visible = false;
        this._buildRecordingBox(this._recordingBox);
        this._body.add_child(this._recordingBox);

        this._screenChip = hbox(6, 'aye-screen-attachment');
        this._screenChip.visible = false;
        this._body.add_child(this._screenChip);

        this._errorLabel = wrapLabel('', 'aye-error');
        this._errorLabel.visible = false;
        this._body.add_child(this._errorLabel);

        this._toastLabel = new St.Label({text: '', style_class: 'aye-copy-feedback'});
        this._toastLabel.visible = false;
        this._body.add_child(this._toastLabel);
    }

    _buildQuickSetup(container) {
        container.add_child(wrapLabel(_('Quick Setup'), 'aye-pill-label'));
        container.add_child(wrapLabel(
            _('For ChatGPT, run “codex login” once. More providers and models are in Settings.'),
            'aye-hint',
        ));

        const providerRow = hbox(6);
        this._providerButtons = {};
        for (const [id, label] of [['codex', 'ChatGPT'], ['openai', 'OpenAI'], ['openrouter', 'OpenRouter'], ['ollama', 'Ollama']]) {
            const btn = makeButton(label, 'aye-button aye-secondary-button', () => {
                this._selectSetupProvider(id);
            });
            this._providerButtons[id] = btn;
            providerRow.add_child(btn);
        }
        container.add_child(providerRow);

        this._setupKeyEntry = new St.Entry({
            hint_text: _('Paste API key (sk-...)'),
            style_class: 'aye-entry',
            can_focus: true,
            x_expand: true,
        });
        container.add_child(this._setupKeyEntry);
        this._setupKeyEntry.clutter_text.set_password_char('●');

        const saveBtn = makeButton(_('Save & Start'), 'aye-button aye-primary-button', () => {
            const key = this._setupKeyEntry.get_text().trim();
            if (!['codex', 'ollama'].includes(this._setupProvider) && !key) {
                this._controller.showToast(_('Paste an API key first'));
                return;
            }
            this._controller.saveQuickSetup({
                provider: this._setupProvider,
                model: '', // The backend picks a default. Preferences lists the rest.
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
                ? 'aye-button aye-primary-button'
                : 'aye-button aye-secondary-button';
        }
        this._setupKeyEntry.visible = !['codex', 'ollama'].includes(providerId);
        this._setupKeyEntry.set_hint_text(
            providerId === 'openrouter' ? _('Paste OpenRouter API key') : _('Paste OpenAI API key (sk-...)'),
        );
    }

    _buildRecordingBox(container) {
        this._waveformBox = hbox(4, 'aye-waveform');
        this._waveformBars = [];
        for (let i = 0; i < 14; i++) {
            const bar = new St.Widget({
                style_class: 'aye-waveform-bar',
                y_align: Clutter.ActorAlign.CENTER,
                height: 4,
            });
            this._waveformBars.push(bar);
            this._waveformBox.add_child(bar);
        }
        container.add_child(this._waveformBox);

        const row = hbox(6);
        this._listeningLabel = new St.Label({
            text: _('Listening… (Ctrl+Space to send)'),
            style_class: 'aye-listening-label',
            x_expand: true,
            y_align: Clutter.ActorAlign.CENTER,
        });
        row.add_child(this._listeningLabel);
        row.add_child(makeButton(_('Send'), 'aye-button aye-primary-button', () => {
            this._controller.stopRecording();
        }));
        row.add_child(makeButton(_('Cancel'), 'aye-button aye-secondary-button', () => {
            this._controller.cancel();
        }));
        container.add_child(row);
    }

    // ── Bottom Composer ───────────────────────────────────────

    _buildComposer() {
        const input = hbox(4, 'aye-input-container');

        this._entry = new St.Entry({
            hint_text: _('Ask anything or run a PC task…'),
            style_class: 'aye-prompt-input',
            can_focus: true,
            x_expand: true,
            y_align: Clutter.ActorAlign.CENTER,
        });
        this._entry.clutter_text.connect('activate', () => this._submitEntry());
        input.add_child(this._entry);

        this._cameraBtn = makeIconButton('camera-photo-symbolic', '', _('Attach a screenshot'),
            () => this._controller.captureScreen());
        input.add_child(this._cameraBtn);

        this._micBtn = makeIconButton('audio-input-microphone-symbolic', '', _('Dictate one message'), () => {
            if (this._controller.state.status === State.SPEAKING)
                this._controller.interrupt();
            else if (this._controller.state.voice)
                this._controller.cancel();
            else if (this._controller.state.status === State.LISTENING)
                this._controller.stopRecording();
            else
                this._controller.startRecording();
        });
        input.add_child(this._micBtn);

        this._sendBtn = makeIconButton('go-up-symbolic', 'aye-send', _('Send message'),
            () => this._submitEntry());
        input.add_child(this._sendBtn);
        this._shell.add_child(input);

        const sessionRow = hbox(8);
        this._handsfreeBtn = makeToggle('audio-headphones-symbolic', _('Handsfree'), () => {
            if (this._controller.state.voice)
                this._controller.cancel();
            else
                this._controller.startConversation();
        });
        sessionRow.add_child(this._handsfreeBtn);
        this._desktopBtn = makeToggle('video-display-symbolic', _('Desktop control'), () => {
            this._controller.setDesktop(!this._controller.state.desktop);
        });
        sessionRow.add_child(this._desktopBtn);
        this._interruptBtn = makeButton(_('Interrupt'), 'aye-button aye-secondary-button', () => {
            this._controller.interrupt();
        });
        sessionRow.add_child(this._interruptBtn);
        this._shell.add_child(sessionRow);

        this._desktopNote = wrapLabel(
            '',
            'aye-hint',
        );
        this._shell.add_child(this._desktopNote);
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
        this._statusBadge.set_text(this.statusText(state));
        const connected = state.connectionState === 'connected';
        const idle = state.status === State.IDLE;
        this._stopBtn.visible = connected && (!idle || state.voice || state.desktop);
        this._desktopBtn.reactive = connected && (idle || state.desktop);
        this._desktopBtn.setText(state.desktop ? _('Desktop control on') : _('Desktop control'));
        this._desktopNote.visible = state.desktop;
        this._desktopNote.set_text(state.config?.safety?.command_approval === 'auto'
            ? _('Aye can view the screen and use the mouse and keyboard. It asks before risky steps. Ctrl+Shift+Esc stops it.')
            : _('Aye can view the screen and use the mouse and keyboard. You approve each action or the whole task.'));
        this._desktopBtn.set_checked(state.desktop);
        this._interruptBtn.visible = state.status === State.SPEAKING;
        this._handsfreeBtn.visible = !!state.capabilities?.tts;
        const live = {gemini_live: 'Gemini Live', openai_realtime: 'OpenAI Realtime'}[state.config?.voice?.mode];
        this._handsfreeBtn.reactive = connected && (idle || state.voice) && (!!live || !state.needsSetup) && !!state.capabilities?.voice;
        this._handsfreeBtn.setText(state.voice ? _('End handsfree') : live || _('Handsfree'));
        this._handsfreeBtn.set_checked(state.voice);
        this._cameraBtn.visible = !!state.capabilities?.screen;
        this._cameraBtn.reactive = connected && idle;
        this._micBtn.reactive = connected && !state.needsSetup && !!state.capabilities?.voice;
        this._micBtn.set_checked(state.status === State.LISTENING);
        this._micBtn.accessible_name = state.voice ? _('End voice conversation') : _('Dictate one message');
        const answering = this._controller.canAnswerInWriting;
        this._sendBtn.reactive = connected && !state.needsSetup && (idle || answering);
        this._entry.set_hint_text(answering ? _('Type yes or no…') : _('Ask anything or run a PC task…'));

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
                state.speaking ? _('Hearing you…') : state.config?.voice?.auto_finish === false
                    ? _('Listening… Ctrl+Space to send')
                    : _('Listening… pause to send'),
            );
        }

        // Attached screenshot chip
        this._renderScreenChip(state.attachedScreen);

        // Pending tool approval card
        this._renderApproval(state.pendingApproval);
        this._approvalHint.visible = !!state.pendingApproval && !state.pendingApproval.blocked && !!state.statusMessage;
        this._approvalHint.set_text(state.statusMessage || '');

        // Chat timeline
        this._renderTimeline(state);

        // Error & toast
        this._errorLabel.visible = !!state.error;
        this._errorLabel.set_text(state.error || '');
        this._toastLabel.visible = !!state.toast;
        this._toastLabel.set_text(state.toast || '');
    }

    statusText(state) {
        if (state.status === State.DISCONNECTED)
            return _('Offline');
        if (state.status === State.BACKEND_STARTING)
            return _('Starting…');
        if (state.status !== State.IDLE)
            return _(STATUS_TEXT[state.status]);
        if (state.voice)
            return _('Voice on');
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
            text: `${_('Screenshot attached')}${dims}`,
            style_class: 'aye-screen-attachment-title',
            x_expand: true,
            y_align: Clutter.ActorAlign.CENTER,
        }));
        this._screenChip.add_child(makeButton('✕', 'aye-utility-button', () => {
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
            ? 'aye-risk aye-risk-high'
            : approval.risk === 'low'
                ? 'aye-risk aye-risk-low'
                : 'aye-risk aye-risk-medium';

        const waiting = approval.tool === 'wait_for_user';
        this._approvalBox.add_child(wrapLabel(
            waiting ? _('Your turn') : approval.blocked ? _('Blocked by safety policy') : _(RISK_TEXT[approval.risk] ?? RISK_TEXT.high),
            riskClass,
        ));
        this._approvalBox.add_child(wrapLabel(approval.command || approval.summary, 'aye-command-text'));
        if (approval.detail)
            this._approvalBox.add_child(wrapLabel(approval.detail, 'aye-detail'));

        const btnRow = hbox(6, 'aye-button-row');
        if (!approval.blocked) {
            if (approval.taskScope) {
                btnRow.add_child(makeButton(_('Allow for this task'), 'aye-button aye-primary-button', () => {
                    this._controller.approveTool(true);
                }));
            }
            btnRow.add_child(makeButton(
                waiting ? _('Continue') : approval.taskScope ? _('Allow once') : _('Approve'),
                `aye-button ${approval.taskScope ? 'aye-secondary-button' : 'aye-primary-button'}`,
                () => this._controller.approveTool(),
            ));
        }
        btnRow.add_child(makeButton(
            waiting ? _('I can’t do this') : approval.blocked ? _('Dismiss') : _('Deny'),
            'aye-button aye-secondary-button',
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
            box.add_child(wrapLabel(_('Backend service is not running.'), 'aye-hint'));
            box.add_child(makeButton(_('Start Backend'), 'aye-button aye-primary-button', () => {
                this._controller.startBackend();
            }));
            content.add_child(box);
            return;
        }

        if (state.messages.length === 0 && !state.needsSetup && state.status === State.IDLE) {
            content.add_child(wrapLabel(
                _('Press Ctrl+Space to speak, or type below.'),
                'aye-hint',
            ));
            return;
        }

        let steps = null; // Consecutive steps share one line
        for (const msg of state.messages) {
            if (msg.role !== 'tool')
                steps = null;
            if (msg.role === 'user') {
                content.add_child(wrapLabel(msg.text, 'aye-message-user'));
            } else if (msg.role === 'tool') {
                if (!steps) {
                    const group = hbox(6, 'aye-steps');
                    group.add_child(new St.Widget({style_class: 'aye-steps-line', y_expand: true}));
                    steps = vbox();
                    group.add_child(steps);
                    content.add_child(group);
                }
                this._addStep(steps, msg);
            } else if (msg.role === 'assistant') {
                const box = vbox(4, 'aye-markdown-view');
                if (msg.streaming) {
                    this._streamingLabel = wrapLabel(msg.text || '', 'aye-message-assistant');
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
            const label = state.status === State.TRANSCRIBING ? _('Transcribing') : _('Thinking');
            this._thinkingIndicator = new ThinkingIndicator({label});
            this._thinkingIndicator.start();
            const row = hbox(6);
            row.add_child(this._thinkingIndicator.actor);
            content.add_child(row);
        }

        if (follow)
            this._scrollArea.scrollToBottom();
    }

    // One quiet line for what was done. A click shows the command and its output.
    _addStep(steps, msg) {
        const row = new St.BoxLayout({
            style_class: 'aye-step-row',
            x_expand: true,
            x_align: Clutter.ActorAlign.FILL,
        });
        row.add_child(new St.Icon({
            icon_name: STEP_ICONS[msg.tool] ?? 'system-run-symbolic',
            style_class: 'aye-step-icon',
            y_align: Clutter.ActorAlign.CENTER,
        }));
        const label = new St.Label({
            text: `${String(msg.summary).replace(/\s+/g, ' ')}${msg.running ? '…' : ''}`,
            style_class: 'aye-step-label',
            x_expand: true,
            y_align: Clutter.ActorAlign.CENTER,
        });
        label.clutter_text.set_ellipsize(Pango.EllipsizeMode.END);
        row.add_child(label);
        if (!msg.running && !msg.success)
            row.add_child(new St.Label({text: _('Failed'), style_class: 'aye-step-failed'}));

        const hasDetails = !msg.running && !!msg.output;
        const button = new St.Button({
            style_class: 'aye-step',
            can_focus: hasDetails,
            reactive: hasDetails,
            track_hover: hasDetails,
            x_expand: true,
            child: row,
            accessible_name: label.text,
        });
        steps.add_child(button);
        if (!hasDetails)
            return;
        const details = wrapLabel(msg.output.slice(0, 1000), 'aye-command-output');
        details.visible = this._openSteps.has(msg);
        steps.add_child(details);
        button.connect('clicked', () => {
            details.visible = !details.visible;
            if (details.visible)
                this._openSteps.add(msg);
            else
                this._openSteps.delete(msg);
        });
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
