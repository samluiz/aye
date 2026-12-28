// Tells the backend when the user moves the mouse while vox2ai is using it

import GLib from 'gi://GLib';

const CHECK_MS = 150;
const MOVED_PIXELS = 30;    // Ignores a bumped table.
const SETTLE_MS = 500;      // Our own last movement may still arrive after a step ends.
const START_MS = 1500;      // The user may have just clicked Send or Continue.

export const PointerWatch = class PointerWatch {
    constructor(controller) {
        this._controller = controller;
        this._timer = null;
        this._onUpdate = state => this._sync(state);
        controller.onUpdate(this._onUpdate);
    }

    _sync(state) {
        const active = state.controlling && !state.paused && !state.pendingApproval;
        if (active && !this._timer) {
            this._ignoreFor(START_MS);
            this._timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, CHECK_MS, () => this._check());
        } else if (!active) {
            this._stop();
        }
    }

    _ignoreFor(milliseconds) {
        const until = GLib.get_monotonic_time() / 1000 + milliseconds;
        this._ignoreUntil = Math.max(this._ignoreUntil ?? 0, until);
        this._origin = null;
    }

    _check() {
        if (this._controller.desktopBusy)
            this._ignoreFor(SETTLE_MS);
        if (GLib.get_monotonic_time() / 1000 < this._ignoreUntil)
            return GLib.SOURCE_CONTINUE;
        const [x, y] = global.get_pointer();
        this._origin ??= [x, y];
        if (Math.hypot(x - this._origin[0], y - this._origin[1]) > MOVED_PIXELS) {
            this._controller.pause();
            this._ignoreFor(SETTLE_MS);
        }
        return GLib.SOURCE_CONTINUE;
    }

    _stop() {
        if (this._timer)
            GLib.source_remove(this._timer);
        this._timer = null;
        this._ignoreUntil = 0;
    }

    destroy() {
        this._stop();
        this._controller.offUpdate(this._onUpdate);
    }
};
