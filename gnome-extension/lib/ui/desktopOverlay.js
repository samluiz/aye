// Shows when Aye is using the mouse and keyboard, or is waiting for the user

import Clutter from 'gi://Clutter';
import Pango from 'gi://Pango';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

import {_} from '../i18n.js';

const CARD_WIDTH = 440;
const CARD_MARGIN = 48;

export const DesktopOverlay = class DesktopOverlay {
    constructor(controller) {
        this._controller = controller;
        this._key = '';
        this._actors = [];
        this._onUpdate = state => this._sync(state);
        controller.onUpdate(this._onUpdate);
        this._monitorsId = Main.layoutManager.connect('monitors-changed', () => {
            this._key = '';
            this._sync(controller.state);
        });
    }

    _sync(state) {
        const waiting = state.paused ? _('Paused because you moved the mouse') : state.waitingFor;
        const key = waiting ? `waiting:${waiting}` : state.controlling ? 'controlling' : '';
        if (key === this._key)
            return;
        this._clear();
        this._key = key;
        if (!key)
            return;
        for (const monitor of Main.layoutManager.monitors) {
            // Not reactive, so clicks reach the window below.
            const frame = new St.Widget({
                style_class: `aye-frame ${waiting ? 'aye-frame-waiting' : ''}`.trim(),
                reactive: false,
                x: monitor.x,
                y: monitor.y,
                width: monitor.width,
                height: monitor.height,
            });
            this._add(frame);
        }
        if (waiting)
            this._addCard(waiting);
    }

    _add(actor) {
        Main.layoutManager.addTopChrome(actor);
        this._actors.push(actor);
    }

    _addCard(message) {
        const card = new St.Widget({
            layout_manager: new Clutter.BoxLayout({orientation: Clutter.Orientation.VERTICAL}),
            style_class: 'aye-wait-card',
            reactive: true,
            width: CARD_WIDTH,
        });
        for (const [text, style] of [
            [message, 'aye-wait-text'],
            [_('Aye is not looking at the screen. Press Ctrl+Space when you are done.'), 'aye-hint'],
        ]) {
            const label = new St.Label({text, style_class: style});
            label.clutter_text.set_line_wrap(true);
            label.clutter_text.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR);
            label.clutter_text.set_ellipsize(Pango.EllipsizeMode.NONE);
            card.add_child(label);
        }
        const row = new St.BoxLayout({style_class: 'aye-wait-buttons'});
        for (const [label, style, action] of [
            [_('Continue'), 'aye-primary-button', () => {
                if (this._controller.state.paused)
                    this._controller.resume();
                else
                    this._controller.approveTool();
            }],
            [_('Stop'), 'aye-secondary-button', () => this._controller.cancel()],
        ]) {
            const button = new St.Button({
                label,
                style_class: `aye-button ${style}`,
                can_focus: true,
                track_hover: true,
            });
            button.connect('clicked', action);
            row.add_child(button);
        }
        card.add_child(row);
        this._add(card);
        const monitor = Main.layoutManager.primaryMonitor;
        const [, height] = card.get_preferred_height(CARD_WIDTH);
        card.set_position(
            monitor.x + Math.floor((monitor.width - CARD_WIDTH) / 2),
            monitor.y + Math.floor(monitor.height - height - CARD_MARGIN),
        );
    }

    _clear() {
        for (const actor of this._actors)
            actor.destroy();
        this._actors = [];
    }

    destroy() {
        this._clear();
        this._controller.offUpdate(this._onUpdate);
        Main.layoutManager.disconnect(this._monitorsId);
    }
};
