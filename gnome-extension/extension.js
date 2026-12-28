// Aye GNOME Shell Extension — simple, plug-and-play desktop agent

import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

import {Controller} from './lib/controller.js';
import {loadLanguage} from './lib/i18n.js';
import {Notifications} from './lib/notifications.js';
import {PointerWatch} from './lib/pointerWatch.js';
import {SoundFeedback} from './lib/soundFeedback.js';
import {DesktopOverlay} from './lib/ui/desktopOverlay.js';
import {PanelIndicator} from './lib/ui/panelIndicator.js';
import {State} from './lib/state.js';
import {manageWindows, stopExpectingWindow} from './lib/windows.js';

export default class AyeExtension extends Extension {
    constructor(...args) {
        super(...args);
        this._settings = null;
        this._controller = null;
        this._indicator = null;
        this._overlay = null;
        this._pointerWatch = null;
        this._keybindingActive = false;
        this._shortcutSignalId = null;
        this._languageSignalId = null;
    }

    enable() {
        try {
            this._settings = this.getSettings();
            const language = loadLanguage(this._settings, this.path);
            const sound = new SoundFeedback(this._settings);
            const notifications = new Notifications(
                () => !!(this._indicator && this._indicator.menu.isOpen),
            );

            this._controller = new Controller(this._settings, sound, notifications);
            this._controller.setLanguage(language);
            this._buildInterface();
            this._pointerWatch = new PointerWatch(this._controller);
            this._controller.setWindowsHandler(manageWindows);

            this._controller.startBackend();
            Main.wm.addKeybinding(
                'emergency-stop-shortcut', this._settings,
                Meta.KeyBindingFlags.IGNORE_AUTOREPEAT, Shell.ActionMode.ALL,
                () => this._controller?.cancel(),
            );
            this._syncKeybinding();

            this._shortcutSignalId = this._settings.connect(
                'changed::shortcut-enabled',
                () => this._syncKeybinding(),
            );
            this._languageSignalId = this._settings.connect('changed::interface-language', () => {
                this._controller.setLanguage(loadLanguage(this._settings, this.path));
                this._buildInterface();
            });
        } catch (e) {
            log(`[aye] enable error: ${e}\n${e.stack || ''}`);
        }
    }

    // Built again when the language changes. The conversation is in the controller.
    _buildInterface() {
        this._overlay?.destroy();
        this._indicator?.destroy();
        this._indicator = new PanelIndicator(this._controller);
        Main.panel.addToStatusArea('aye', this._indicator, 1, 'right');
        this._overlay = new DesktopOverlay(this._controller);
    }

    _syncKeybinding() {
        const enabled = this._settings?.get_boolean('shortcut-enabled') ?? true;
        if (enabled && !this._keybindingActive) {
            try {
                Main.wm.addKeybinding(
                    'activate-shortcut',
                    this._settings,
                    Meta.KeyBindingFlags.IGNORE_AUTOREPEAT,
                    Shell.ActionMode.ALL,
                    () => this._onActivateShortcut(),
                );
                this._keybindingActive = true;
            } catch (e) {
                log(`[aye] keybinding registration failed: ${e}`);
            }
        } else if (!enabled && this._keybindingActive) {
            try {
                Main.wm.removeKeybinding('activate-shortcut');
            } catch (_e) {}
            this._keybindingActive = false;
        }
    }

    _onActivateShortcut() {
        if (!this._controller || !this._indicator)
            return;

        const status = this._controller.state.status;
        if (this._controller.state.paused) {
            this._controller.resume();
            return;
        }
        // During an approval this skips the question, or says a requested step is done.
        if (status === State.SPEAKING || status === State.APPROVAL_REQUIRED) {
            this._controller.interrupt();
            return;
        }
        if (status === State.LISTENING) {
            this._controller.stopRecording();
            return;
        }

        if (!this._indicator.menu.isOpen) {
            this._indicator.skipNextFocus();
            this._indicator.menu.open();
        }

        if (status === State.IDLE && !this._controller.state.needsSetup)
            this._controller.startRecording();
        else
            this._indicator._assistantItem?.focusInput();
    }

    disable() {
        Main.wm.removeKeybinding('emergency-stop-shortcut');
        if (this._shortcutSignalId && this._settings) {
            this._settings.disconnect(this._shortcutSignalId);
            this._shortcutSignalId = null;
        }
        if (this._languageSignalId && this._settings) {
            this._settings.disconnect(this._languageSignalId);
            this._languageSignalId = null;
        }
        if (this._keybindingActive) {
            try {
                Main.wm.removeKeybinding('activate-shortcut');
            } catch (_e) {}
            this._keybindingActive = false;
        }
        stopExpectingWindow();
        this._pointerWatch?.destroy();
        this._pointerWatch = null;
        this._overlay?.destroy();
        this._overlay = null;
        if (this._indicator) {
            this._indicator.destroy();
            this._indicator = null;
        }
        if (this._controller) {
            this._controller.destroy();
            this._controller = null;
        }
        this._settings = null;
    }
}
