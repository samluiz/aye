// Single-page, plug-and-play GNOME Preferences for vox2ai
// Talks directly to the local WebSocket backend so config.toml stays the single source of truth.

import Adw from 'gi://Adw';
import Gio from 'gi://Gio';
import Gtk from 'gi://Gtk';
import {Connection} from './lib/connection.js';
import {ExtensionPreferences, gettext as _} from 'resource:///org/gnome/Shell/Extensions/js/extensions/prefs.js';

const VOICE_MODES = ['local', 'gemini_live', 'openai_realtime'];
const PROVIDERS = [
    {id: 'gemini', label: 'Gemini (Antigravity)', defaultModel: ''},
    {id: 'claude', label: 'Claude Code', defaultModel: ''},
    {id: 'opencode', label: 'OpenCode Go', defaultModel: ''},
    {id: 'codex', label: 'ChatGPT (Codex CLI)', defaultModel: ''},
    {id: 'openai', label: 'OpenAI', defaultModel: 'gpt-4.1-mini'},
    {id: 'openrouter', label: 'OpenRouter', defaultModel: 'openai/gpt-4.1-mini'},
    {id: 'ollama', label: 'Ollama (Local)', defaultModel: 'llama3.2'},
    {id: 'lmstudio', label: 'LM Studio (Local)', defaultModel: 'local-model'},
    {id: 'custom', label: 'Custom OpenAI-Compatible', defaultModel: 'gpt-4.1-mini'},
];

const WHISPER_MODELS = ['tiny', 'base', 'small', 'medium'];
const LANGUAGES = [
    {id: 'auto', label: 'Auto-detect'},
    {id: 'en', label: 'English'},
    {id: 'pt', label: 'Portuguese'},
    {id: 'es', label: 'Spanish'},
    {id: 'fr', label: 'French'},
    {id: 'de', label: 'German'},
];
const APPROVAL_MODES = [
    {id: 'ask', label: 'Always ask before running'},
    {id: 'safe_only', label: 'Auto-run read-only commands'},
];

function runSystemctl(args) {
    return new Promise((resolve) => {
        try {
            const proc = new Gio.Subprocess({
                argv: ['systemctl', '--user', ...args],
                flags: Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE,
            });
            proc.init(null);
            proc.communicate_utf8_async(null, null, (sub, res) => {
                try {
                    const [, stdout, stderr] = sub.communicate_utf8_finish(res);
                    resolve({ok: sub.get_exit_status() === 0, stdout: (stdout || '').trim(), stderr: (stderr || '').trim()});
                } catch (e) {
                    resolve({ok: false, stdout: '', stderr: String(e)});
                }
            });
        } catch (e) {
            resolve({ok: false, stdout: '', stderr: String(e)});
        }
    });
}

export default class Vox2aiPreferences extends ExtensionPreferences {
    fillPreferencesWindow(window) {
        const settings = this.getSettings();
        window.set_default_size(600, 660);

        const page = new Adw.PreferencesPage({title: _('vox2ai'), icon_name: 'preferences-system-symbolic'});
        window.add(page);

        let connection = null;
        let devices = [{id: '', label: 'Automatic (Default)'}];
        let micTesting = false;
        let syncing = false;

        const send = (payload) => {
            return connection?.send(payload) ?? false;
        };

        // ── 1. AI Provider ────────────────────────────────────
        const aiGroup = new Adw.PreferencesGroup({
            title: _('AI Provider'),
            description: _('Sign in using codex login, agy login, claude auth login or OpenCode /connect. Gemini, Claude and OpenCode Go support text chat only. Leave Model blank for automatic selection.'),
        });
        page.add(aiGroup);

        const providerRow = new Adw.ComboRow({
            title: _('Provider'),
            model: Gtk.StringList.new(PROVIDERS.map(p => p.label)),
        });
        aiGroup.add(providerRow);

        const modelRow = new Adw.EntryRow({title: _('Model')});
        aiGroup.add(modelRow);

        const apiKeyRow = new Adw.PasswordEntryRow({title: _('API Key')});
        aiGroup.add(apiKeyRow);

        const baseUrlRow = new Adw.EntryRow({title: _('Base URL (optional)')});
        modelRow.visible = false;
        apiKeyRow.visible = false;
        baseUrlRow.visible = false;
        aiGroup.add(baseUrlRow);

        const aiStatusRow = new Adw.ActionRow({
            title: _('Connection'),
            subtitle: _('Connecting to local backend…'),
        });
        const testBtn = new Gtk.Button({label: _('Test'), valign: Gtk.Align.CENTER});
        const saveAiBtn = new Gtk.Button({label: _('Save'), valign: Gtk.Align.CENTER});
        saveAiBtn.add_css_class('suggested-action');
        aiStatusRow.add_suffix(testBtn);
        aiStatusRow.add_suffix(saveAiBtn);
        aiGroup.add(aiStatusRow);

        const selectedProvider = () => PROVIDERS[providerRow.selected] || PROVIDERS[0];

        providerRow.connect('notify::selected', () => {
            const p = selectedProvider();
            baseUrlRow.visible = p.id === 'custom';
            apiKeyRow.visible = !['codex', 'gemini', 'claude', 'opencode', 'ollama', 'lmstudio'].includes(p.id);
            modelRow.visible = p.id !== 'codex';
            if (!syncing)
                modelRow.set_text(p.defaultModel);
            if (!syncing)
                apiKeyRow.set_text('');
        });

        testBtn.connect('clicked', () => {
            const p = selectedProvider();
            aiStatusRow.set_subtitle(_('Testing connection…'));
            send({
                type: 'test_provider',
                llm: {
                    provider: p.id,
                    model: p.id === 'codex' ? '' : modelRow.get_text().trim(),
                    base_url: p.id === 'custom' ? baseUrlRow.get_text().trim() : '',
                    api_key: apiKeyRow.visible ? apiKeyRow.get_text().trim() : '',
                },
            });
        });

        saveAiBtn.connect('clicked', () => {
            const p = selectedProvider();
            const llm = {
                provider: p.id,
                model: p.id === 'codex' ? '' : modelRow.get_text().trim() || p.defaultModel,
                base_url: p.id === 'custom' ? baseUrlRow.get_text().trim() : '',
            };
            const key = apiKeyRow.get_text().trim();
            if (key && apiKeyRow.visible)
                llm.api_key = key;
            if (send({type: 'update_settings', patch: {llm}})) {
                apiKeyRow.set_text('');
                aiStatusRow.set_subtitle(_('Saved.'));
            }
        });

        // ── 2. Voice & Microphone ─────────────────────────────
        const voiceGroup = new Adw.PreferencesGroup({title: _('Voice')});
        page.add(voiceGroup);
        const modeRow = new Adw.ComboRow({
            title: _('Handsfree voice'),
            subtitle: _('Live modes send microphone audio to the selected provider and require API access.'),
            model: Gtk.StringList.new(['Local speech', 'Gemini Live', 'OpenAI Realtime']),
        });
        voiceGroup.add(modeRow);

        const micRow = new Adw.ComboRow({
            title: _('Microphone'),
            model: Gtk.StringList.new(devices.map(d => d.label)),
        });
        voiceGroup.add(micRow);

        const whisperRow = new Adw.ComboRow({
            title: _('Whisper Model'),
            model: Gtk.StringList.new(WHISPER_MODELS),
        });
        voiceGroup.add(whisperRow);

        const langRow = new Adw.ComboRow({
            title: _('Language'),
            model: Gtk.StringList.new(LANGUAGES.map(l => l.label)),
        });
        voiceGroup.add(langRow);

        const autoStopRow = new Adw.SwitchRow({
            title: _('Auto-send after silence'),
            active: true,
        });
        voiceGroup.add(autoStopRow);

        const micTestRow = new Adw.ActionRow({title: _('Microphone Test')});
        const levelBar = new Gtk.LevelBar({
            min_value: 0,
            max_value: 1,
            width_request: 140,
            valign: Gtk.Align.CENTER,
        });
        const micTestBtn = new Gtk.Button({label: _('Test Mic'), valign: Gtk.Align.CENTER});
        micTestRow.add_suffix(levelBar);
        micTestRow.add_suffix(micTestBtn);
        voiceGroup.add(micTestRow);

        const saveVoice = () => {
            if (syncing)
                return;
            const dev = devices[micRow.selected] || {id: ''};
            const lang = LANGUAGES[langRow.selected] || LANGUAGES[0];
            send({
                type: 'update_settings',
                patch: {
                    voice: {
                        mode: VOICE_MODES[modeRow.selected] || 'local',
                        input_device: dev.id,
                        whisper_model: WHISPER_MODELS[whisperRow.selected] || 'small',
                        language: lang.id,
                        auto_finish: autoStopRow.active,
                    },
                },
            });
        };

        modeRow.connect('notify::selected', saveVoice);
        micRow.connect('notify::selected', saveVoice);
        whisperRow.connect('notify::selected', saveVoice);
        langRow.connect('notify::selected', saveVoice);
        autoStopRow.connect('notify::active', saveVoice);

        micTestBtn.connect('clicked', () => {
            if (micTesting) {
                micTesting = false;
                micTestBtn.set_label(_('Test Mic'));
                levelBar.set_value(0);
                send({type: 'stop_audio_test'});
            } else {
                micTesting = true;
                micTestBtn.set_label(_('Stop'));
                const dev = devices[micRow.selected] || {id: ''};
                send({type: 'start_audio_test', device: dev.id});
            }
        });

        // ── 3. Safety ─────────────────────────────────────────
        const safetyGroup = new Adw.PreferencesGroup({title: _('Safety')});
        page.add(safetyGroup);

        const approvalRow = new Adw.ComboRow({
            title: _('Command Approval'),
            subtitle: _('Destructive commands are always blocked.'),
            model: Gtk.StringList.new(APPROVAL_MODES.map(m => m.label)),
        });
        safetyGroup.add(approvalRow);

        approvalRow.connect('notify::selected', () => {
            if (syncing)
                return;
            const mode = APPROVAL_MODES[approvalRow.selected] || APPROVAL_MODES[0];
            send({type: 'update_settings', patch: {safety: {command_approval: mode.id}}});
        });

        // ── 4. Desktop & Service ──────────────────────────────
        const desktopGroup = new Adw.PreferencesGroup({title: _('Desktop & Service')});
        page.add(desktopGroup);

        const shortcutRow = new Adw.SwitchRow({
            title: _('Global Shortcut (Ctrl+Space)'),
            subtitle: _('Open vox2ai and start listening from anywhere.'),
        });
        settings.bind('shortcut-enabled', shortcutRow, 'active', Gio.SettingsBindFlags.DEFAULT);
        desktopGroup.add(shortcutRow);
        desktopGroup.add(new Adw.ActionRow({
            title: _('Emergency stop: Ctrl+Shift+Esc'),
            subtitle: _('Ends voice, cancels the task, and turns off desktop access. Always available while the extension is enabled.'),
        }));

        const soundRow = new Adw.SwitchRow({title: _('Sound Feedback')});
        settings.bind('sound-feedback', soundRow, 'active', Gio.SettingsBindFlags.DEFAULT);
        desktopGroup.add(soundRow);

        const serviceRow = new Adw.ActionRow({
            title: _('Backend Service'),
            subtitle: _('Checking…'),
        });
        const restartBtn = new Gtk.Button({label: _('Restart'), valign: Gtk.Align.CENTER});
        restartBtn.connect('clicked', async () => {
            serviceRow.set_subtitle(_('Restarting…'));
            await runSystemctl(['restart', 'vox2ai.service']);
            const st = await runSystemctl(['is-active', 'vox2ai.service']);
            serviceRow.set_subtitle(st.ok ? _('Running') : _('Stopped'));
            connectWs();
        });
        serviceRow.add_suffix(restartBtn);
        desktopGroup.add(serviceRow);

        // ── WebSocket sync with backend ───────────────────────
        const applySettingsEvent = (event) => {
            const cfg = event.config;
            if (!cfg)
                return;
            syncing = true;
            try {
                const pIdx = PROVIDERS.findIndex(p => p.id === cfg.llm?.provider);
                providerRow.set_selected(pIdx >= 0 ? pIdx : 0);
                modelRow.set_text(cfg.llm?.model || '');
                baseUrlRow.set_text(cfg.llm?.base_url || '');
                baseUrlRow.visible = cfg.llm?.provider === 'custom';
                apiKeyRow.visible = !['codex', 'gemini', 'claude', 'opencode', 'ollama', 'lmstudio'].includes(cfg.llm?.provider);
                modelRow.visible = cfg.llm?.provider !== 'codex';
                aiStatusRow.set_subtitle(
                    cfg.needs_setup
                        ? _('Finish provider setup; for ChatGPT, run “codex login”')
                        : cfg.llm?.api_key_configured
                            ? `Configured (${cfg.llm.api_key_preview || 'key set'})`
                            : `Ready (${cfg.llm?.provider})`,
                );

                devices = [{id: '', label: 'Automatic (Default)'}];
                for (const d of event.audio_devices || [])
                    devices.push({id: d.id, label: d.label});
                micRow.set_model(Gtk.StringList.new(devices.map(d => d.label)));
                const dIdx = devices.findIndex(d => d.id === (cfg.voice?.input_device || ''));
                micRow.set_selected(dIdx >= 0 ? dIdx : 0);

                const wIdx = WHISPER_MODELS.indexOf(cfg.voice?.whisper_model || 'small');
                whisperRow.set_selected(wIdx >= 0 ? wIdx : 2);

                const lIdx = LANGUAGES.findIndex(l => l.id === (cfg.voice?.language || 'auto'));
                langRow.set_selected(lIdx >= 0 ? lIdx : 0);

                modeRow.set_selected(Math.max(0, VOICE_MODES.indexOf(cfg.voice?.mode)));
                autoStopRow.set_active(cfg.voice?.auto_finish !== false);

                const aIdx = APPROVAL_MODES.findIndex(m => m.id === (cfg.safety?.command_approval || 'ask'));
                approvalRow.set_selected(aIdx >= 0 ? aIdx : 0);
            } finally {
                syncing = false;
            }
        };

        const connectWs = () => {
            connection?.disconnect();
            connection = new Connection("127.0.0.1", settings.get_int("backend-port") || 8765);
            connection.onEvent((type, event) => {
                if (type === "state") {
                    const connected = event === "connected";
                    testBtn.sensitive = connected;
                    saveAiBtn.sensitive = connected;
                    micTestBtn.sensitive = connected;
                    serviceRow.set_subtitle(connected ? _("Running") : _("Connecting to backend…"));
                    if (connected)
                        send({type: "get_settings"});
                    else {
                        micTesting = false;
                        micTestBtn.set_label(_("Test Mic"));
                        levelBar.set_value(0);
                    }
                    return;
                }
                if (event.type === "settings")
                    applySettingsEvent(event);
                else if (event.type === "provider_test_result")
                    aiStatusRow.set_subtitle(event.message || (event.ok ? _("Connected") : _("Failed")));
                else if (event.type === "audio_test_level" && micTesting)
                    levelBar.set_value(Math.min(1, (event.rms || 0) * 14));
                else if (event.type === "error")
                    aiStatusRow.set_subtitle(event.message || _("Request failed"));
            });
            connection.connect();
        };

        connectWs();

        window.connect('close-request', () => {
            if (micTesting)
                send({type: 'stop_audio_test'});
            connection?.disconnect();
            connection = null;
            return false;
        });
    }
}
