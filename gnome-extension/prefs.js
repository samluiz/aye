// Single-page, plug-and-play GNOME Preferences for Aye
// Talks directly to the local WebSocket backend so config.toml stays the single source of truth.

import Adw from 'gi://Adw';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Gtk from 'gi://Gtk';
import {Connection} from './lib/connection.js';
import {INTERFACE_LANGUAGES, _, N_, fill, loadLanguage} from './lib/i18n.js';
import {ExtensionPreferences} from 'resource:///org/gnome/Shell/Extensions/js/extensions/prefs.js';

const VOICE_MODES = ['local', 'gemini_live', 'openai_realtime'];
const PROVIDERS = [
    {id: 'gemini', label: 'Gemini (Antigravity)', hint: N_('Text chat only. Sign in from a terminal with “agy login”.')},
    {id: 'claude', label: 'Claude Code', hint: N_('Sign in from a terminal with “claude auth login”.')},
    {id: 'opencode', label: 'OpenCode Go', hint: N_('Text chat only. Connect it in OpenCode with “/connect”.')},
    {id: 'codex', label: 'ChatGPT (Codex)', hint: N_('Sign in from a terminal with “codex login”.')},
    {id: 'openai', label: 'OpenAI', needsKey: true},
    {id: 'google', label: 'Gemini API', needsKey: true, hint: N_('Uses a Google AI Studio API key.')},
    {id: 'openrouter', label: 'OpenRouter', needsKey: true},
    {id: 'ollama', label: N_('Ollama (Local)'), hint: N_('Runs on this computer.')},
    {id: 'lmstudio', label: N_('LM Studio (Local)'), hint: N_('Runs on this computer.')},
    {id: 'custom', label: N_('Custom'), needsKey: true, hint: N_('Any API compatible with OpenAI.')},
];
const AUTOMATIC = {id: '', label: N_('Automatic')};
const OTHER = {id: null, label: N_('Other…')};

const WHISPER_MODELS = ['parakeet', 'tiny', 'base', 'small', 'medium'];
const WHISPER_LABELS = [N_('Fast'), 'Whisper tiny', 'Whisper base', 'Whisper small', 'Whisper medium'];
const LANGUAGES = [
    {id: 'auto', label: N_('Auto-detect')},
    {id: 'en', label: N_('English')},
    {id: 'pt', label: N_('Portuguese')},
    {id: 'es', label: N_('Spanish')},
    {id: 'fr', label: N_('French')},
    {id: 'de', label: N_('German')},
];
const APPROVAL_MODES = [
    {id: 'ask', label: N_('Always ask before running')},
    {id: 'safe_only', label: N_('Auto-run read-only commands')},
    {id: 'auto', label: N_('Automatic, confirm risky actions')},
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

export default class AyePreferences extends ExtensionPreferences {
    fillPreferencesWindow(window) {
        const settings = this.getSettings();
        window.set_default_size(600, 660);

        // The page is built again when the language changes. Unsaved provider edits move along.
        let open = this._buildPage(window, settings);
        const languageId = settings.connect('changed::interface-language', () => {
            // Not during the signal of a row that is about to be removed.
            GLib.idle_add(GLib.PRIORITY_DEFAULT_IDLE, () => {
                if (open) {
                    const draft = open.draft();
                    open.close();
                    window.remove(open.page);
                    open = this._buildPage(window, settings, draft);
                }
                return GLib.SOURCE_REMOVE;
            });
        });
        window.connect('close-request', () => {
            settings.disconnect(languageId);
            open?.close();
            open = null;
            return false;
        });
    }

    _buildPage(window, settings, draft = null) {
        const language = loadLanguage(settings, this.path);
        const page = new Adw.PreferencesPage({title: 'Aye', icon_name: 'preferences-system-symbolic'});
        window.add(page);

        let closed = false;
        let connection = null;
        let voices = [];
        let devices = [{id: '', label: _('Automatic (Default)')}];
        let micTesting = false;
        let syncing = false;

        const send = (payload) => {
            return connection?.send(payload) ?? false;
        };

        // ── Interface language ────────────────────────────────
        const languageGroup = new Adw.PreferencesGroup();
        page.add(languageGroup);
        const languageRow = new Adw.ComboRow({
            title: _('Interface language'),
            subtitle: _('Speech and replies have their own language.'),
            // Each language is written in itself, so it can be found from any other one.
            model: Gtk.StringList.new([_('Automatic'), 'Português', 'English']),
            selected: Math.max(0, INTERFACE_LANGUAGES.indexOf(settings.get_string('interface-language'))),
        });
        languageRow.connect('notify::selected', () => {
            settings.set_string('interface-language', INTERFACE_LANGUAGES[languageRow.selected]);
        });
        languageGroup.add(languageRow);

        // ── 1. AI Provider ────────────────────────────────────
        const aiGroup = new Adw.PreferencesGroup({title: _('AI Provider')});
        page.add(aiGroup);

        const providerRow = new Adw.ComboRow({
            title: _('Provider'),
            model: Gtk.StringList.new(PROVIDERS.map(p => _(p.label))),
        });
        aiGroup.add(providerRow);

        const baseUrlRow = new Adw.EntryRow({title: _('Base URL')});
        aiGroup.add(baseUrlRow);

        const apiKeyRow = new Adw.PasswordEntryRow({title: _('API Key')});
        aiGroup.add(apiKeyRow);

        const modelRow = new Adw.ComboRow({
            title: _('Model'),
            enable_search: true,
            search_match_mode: Gtk.StringFilterMatchMode.SUBSTRING,
            expression: Gtk.PropertyExpression.new(Gtk.StringObject.$gtype, null, 'string'),
        });
        aiGroup.add(modelRow);

        const otherModelRow = new Adw.EntryRow({title: _('Model name')});
        aiGroup.add(otherModelRow);

        const aiStatusRow = new Adw.ActionRow({
            title: _('Connection'),
            subtitle: _('Connecting to local backend…'),
        });
        const testBtn = new Gtk.Button({label: _('Test'), valign: Gtk.Align.CENTER});
        const saveAiBtn = new Gtk.Button({label: _('Save'), valign: Gtk.Align.CENTER, sensitive: false});
        saveAiBtn.add_css_class('suggested-action');
        aiStatusRow.add_suffix(testBtn);
        aiStatusRow.add_suffix(saveAiBtn);
        aiGroup.add(aiStatusRow);

        let connected = false;
        let aiDirty = false;
        let savedLlm = {};
        let models = [AUTOMATIC];

        const selectedProvider = () => PROVIDERS[providerRow.selected] || PROVIDERS[0];
        const selectedModel = () => {
            const model = models[modelRow.selected] || AUTOMATIC;
            return model === OTHER ? otherModelRow.get_text().trim() : model.id;
        };

        const setDirty = (dirty) => {
            aiDirty = dirty;
            saveAiBtn.sensitive = connected && dirty;
            if (dirty)
                aiStatusRow.set_subtitle(_('Not saved yet'));
        };

        const modelNames = () => Gtk.StringList.new(
            models.map(m => m === AUTOMATIC || m === OTHER ? _(m.label) : m.label));

        const showModels = (available, current) => {
            const known = !current || available.some(m => m.id === current);
            models = [
                AUTOMATIC,
                ...known ? [] : [{id: current, label: current}],
                ...available,
                OTHER,
            ];
            const wasSyncing = syncing;
            syncing = true;
            modelRow.set_model(modelNames());
            modelRow.set_selected(Math.max(0, models.findIndex(m => m.id === current)));
            otherModelRow.visible = false;
            syncing = wasSyncing;
        };

        const syncProviderRows = () => {
            const p = selectedProvider();
            providerRow.set_subtitle(p.hint ? _(p.hint) : '');
            baseUrlRow.visible = p.id === 'custom';
            apiKeyRow.visible = !!p.needsKey;
        };

        const llmPayload = () => {
            const p = selectedProvider();
            const key = p.needsKey ? apiKeyRow.get_text().trim() : '';
            return {
                provider: p.id,
                model: selectedModel(),
                base_url: p.id === 'custom' ? baseUrlRow.get_text().trim() : '',
                ...key ? {api_key: key} : {},
            };
        };

        const loadModels = () => {
            if (send({type: 'list_models', llm: llmPayload()}))
                modelRow.set_subtitle(_('Loading models…'));
        };

        providerRow.connect('notify::selected', () => {
            syncProviderRows();
            if (syncing)
                return;
            apiKeyRow.set_text('');
            const p = selectedProvider();
            showModels([], p.id === savedLlm.provider ? savedLlm.model : '');
            setDirty(true);
            loadModels();
        });

        modelRow.connect('notify::selected', () => {
            if (syncing)
                return;
            otherModelRow.visible = models[modelRow.selected] === OTHER;
            if (otherModelRow.visible)
                otherModelRow.grab_focus();
            setDirty(true);
        });

        for (const row of [otherModelRow, baseUrlRow, apiKeyRow]) {
            row.connect('changed', () => {
                if (!syncing)
                    setDirty(true);
            });
        }
        // Enter loads the list, so a half-typed key or address is never sent.
        for (const row of [baseUrlRow, apiKeyRow])
            row.connect('entry-activated', loadModels);

        testBtn.connect('clicked', () => {
            aiStatusRow.set_subtitle(_('Testing connection…'));
            send({type: 'test_provider', llm: llmPayload()});
        });

        saveAiBtn.connect('clicked', () => {
            if (send({type: 'update_settings', patch: {llm: llmPayload()}})) {
                syncing = true;
                apiKeyRow.set_text('');
                syncing = false;
                setDirty(false);
                aiStatusRow.set_subtitle(_('Saving…'));
            }
        });
        showModels([], '');
        if (draft) {
            syncing = true;
            ({savedLlm, models} = draft);
            providerRow.set_selected(draft.provider);
            baseUrlRow.set_text(draft.baseUrl);
            apiKeyRow.set_text(draft.apiKey);
            otherModelRow.set_text(draft.otherModel);
            modelRow.set_model(modelNames());
            modelRow.set_selected(draft.model);
            otherModelRow.visible = models[draft.model] === OTHER;
            syncing = false;
            setDirty(true);
        }
        syncProviderRows();

        // ── 2. Voice & Microphone ─────────────────────────────
        const voiceGroup = new Adw.PreferencesGroup({title: _('Voice')});
        page.add(voiceGroup);
        const modeRow = new Adw.ComboRow({
            title: _('Handsfree voice'),
            subtitle: _('Live modes send microphone audio to the selected provider and require API access.'),
            model: Gtk.StringList.new([_('Local speech'), 'Gemini Live', 'OpenAI Realtime']),
        });
        voiceGroup.add(modeRow);

        const micRow = new Adw.ComboRow({
            title: _('Microphone'),
            model: Gtk.StringList.new(devices.map(d => d.label)),
        });
        voiceGroup.add(micRow);

        const whisperRow = new Adw.ComboRow({
            title: _('Speech Recognition'),
            subtitle: _('Fast is recommended and covers 25 European languages. Others use Whisper small.'),
            model: Gtk.StringList.new(WHISPER_LABELS.map(_)),
        });
        voiceGroup.add(whisperRow);

        const langRow = new Adw.ComboRow({
            title: _('Speech language'),
            model: Gtk.StringList.new(LANGUAGES.map(l => _(l.label))),
        });
        voiceGroup.add(langRow);

        const speakerRow = new Adw.ComboRow({
            title: _('Reply Voice'),
            model: Gtk.StringList.new([]),
        });
        const listenBtn = new Gtk.Button({label: _('Listen'), valign: Gtk.Align.CENTER});
        speakerRow.add_suffix(listenBtn);
        voiceGroup.add(speakerRow);
        listenBtn.connect('clicked', () => {
            send({type: 'preview_voice', voice: voices[speakerRow.selected]?.id || ''});
        });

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
                        whisper_model: WHISPER_MODELS[whisperRow.selected] || 'parakeet',
                        language: lang.id,
                        voice: voices[speakerRow.selected]?.id || '',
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
        speakerRow.connect('notify::selected', saveVoice);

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
        const safetyGroup = new Adw.PreferencesGroup({
            title: _('Safety'),
            description: _('Blocked commands never run. Requests made by voice are confirmed by voice.'),
        });
        page.add(safetyGroup);

        const approvalRow = new Adw.ComboRow({
            title: _('Command Approval'),
            use_subtitle: true, // The options are too long for the end of the row.
            model: Gtk.StringList.new(APPROVAL_MODES.map(m => _(m.label))),
        });
        safetyGroup.add(approvalRow);

        approvalRow.connect('notify::selected', () => {
            if (syncing)
                return;
            const mode = APPROVAL_MODES[approvalRow.selected] || APPROVAL_MODES[0];
            send({type: 'update_settings', patch: {safety: {command_approval: mode.id}}});
        });

        // ── 4. Desktop & Service ──────────────────────────────
        const desktopGroup = new Adw.PreferencesGroup({title: _('Desktop and Service')});
        page.add(desktopGroup);

        const shortcutRow = new Adw.SwitchRow({
            title: _('Global Shortcut (Ctrl+Space)'),
            subtitle: _('Open Aye and start listening from anywhere.'),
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
            await runSystemctl(['restart', 'aye.service']);
            const st = await runSystemctl(['is-active', 'aye.service']);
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
                // Voice and safety rows save on their own. Keep unsaved provider edits.
                if (!aiDirty) {
                    const changed = JSON.stringify(savedLlm) !== JSON.stringify(cfg.llm);
                    savedLlm = cfg.llm || {};
                    const pIdx = PROVIDERS.findIndex(p => p.id === savedLlm.provider);
                    providerRow.set_selected(pIdx >= 0 ? pIdx : 0);
                    baseUrlRow.set_text(savedLlm.base_url || '');
                    syncProviderRows();
                    if (changed) {
                        showModels([], savedLlm.model || '');
                        loadModels();
                    }
                    const label = _(selectedProvider().label);
                    aiStatusRow.set_subtitle(
                        cfg.needs_setup
                            ? _('Setup not finished')
                            : fill(savedLlm.api_key_configured
                                ? _('Using {provider} · API key saved') : _('Using {provider}'), {provider: label}),
                    );
                }

                devices = [{id: '', label: _('Automatic (Default)')}];
                for (const d of event.audio_devices || [])
                    devices.push({id: d.id, label: d.label});
                micRow.set_model(Gtk.StringList.new(devices.map(d => d.label)));
                const dIdx = devices.findIndex(d => d.id === (cfg.voice?.input_device || ''));
                micRow.set_selected(dIdx >= 0 ? dIdx : 0);

                const wIdx = WHISPER_MODELS.indexOf(cfg.voice?.whisper_model || 'parakeet');
                whisperRow.set_selected(wIdx >= 0 ? wIdx : 0);

                const lIdx = LANGUAGES.findIndex(l => l.id === (cfg.voice?.language || 'auto'));
                langRow.set_selected(lIdx >= 0 ? lIdx : 0);

                voices = event.voices || [];
                speakerRow.set_model(Gtk.StringList.new(voices.map(v => v.label)));
                speakerRow.set_selected(Math.max(0, voices.findIndex(v => v.id === (cfg.voice?.voice || ''))));

                modeRow.set_selected(Math.max(0, VOICE_MODES.indexOf(cfg.voice?.mode)));
                autoStopRow.set_active(cfg.voice?.auto_finish !== false);

                const aIdx = APPROVAL_MODES.findIndex(m => m.id === (cfg.safety?.command_approval || 'ask'));
                approvalRow.set_selected(aIdx >= 0 ? aIdx : 0);
            } finally {
                syncing = false;
            }
        };

        const connectWs = () => {
            if (closed)
                return;
            connection?.disconnect();
            connection = new Connection("127.0.0.1", settings.get_int("backend-port") || 8765);
            connection.onEvent((type, event) => {
                if (type === "state") {
                    connected = event === "connected";
                    testBtn.sensitive = connected;
                    saveAiBtn.sensitive = connected && aiDirty;
                    micTestBtn.sensitive = connected;
                    listenBtn.sensitive = connected;
                    serviceRow.set_subtitle(connected ? _("Running") : _("Connecting to backend…"));
                    if (connected) {
                        send({type: 'set_interface_language', language});
                        send({type: "get_settings"});
                    } else {
                        micTesting = false;
                        micTestBtn.set_label(_("Test Mic"));
                        levelBar.set_value(0);
                    }
                    return;
                }
                if (event.type === "settings")
                    applySettingsEvent(event);
                else if (event.type === "models" && event.provider === selectedProvider().id) {
                    if (models[modelRow.selected] !== OTHER)
                        showModels(event.models || [], selectedModel());
                    modelRow.set_subtitle(event.message || '');
                }
                else if (event.type === "provider_test_result")
                    aiStatusRow.set_subtitle(event.message || (event.ok ? _("Connected") : _("Failed")));
                else if (event.type === "voice_preview") {
                    listenBtn.sensitive = !event.playing;
                    speakerRow.set_subtitle(event.message || '');
                }
                else if (event.type === "audio_test_level" && micTesting)
                    levelBar.set_value(Math.min(1, (event.rms || 0) * 14));
                else if (event.type === "error")
                    aiStatusRow.set_subtitle(event.message || _("Request failed"));
            });
            connection.connect();
        };

        connectWs();

        return {
            page,
            draft: () => aiDirty ? {
                savedLlm,
                models,
                provider: providerRow.selected,
                model: modelRow.selected,
                otherModel: otherModelRow.get_text(),
                baseUrl: baseUrlRow.get_text(),
                apiKey: apiKeyRow.get_text(),
            } : null,
            close: () => {
                closed = true;
                if (micTesting)
                    send({type: 'stop_audio_test'});
                connection?.disconnect();
                connection = null;
            },
        };
    }
}
