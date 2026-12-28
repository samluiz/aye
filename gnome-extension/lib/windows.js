// Work only the compositor can do for the agent: windows, screenshots and typing

import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

function openWindows(workspace = null) {
    return global.display.get_tab_list(Meta.TabList.NORMAL_ALL, workspace);
}

function describe(window) {
    const app = Shell.WindowTracker.get_default().get_window_app(window)?.get_name() ?? '';
    const notes = [
        window.has_focus() ? 'active' : '',
        window.minimized ? 'minimized' : '',
        `workspace ${(window.get_workspace()?.index() ?? 0) + 1}`,
    ].filter(Boolean);
    return `${window.get_id()}. ${app}: ${window.get_title() ?? ''} (${notes.join(', ')})`;
}

function unmaximize(window) {
    // GNOME 49 dropped the argument.
    if (Meta.MaximizeFlags && window.get_maximized)
        window.unmaximize(Meta.MaximizeFlags.BOTH);
    else
        window.unmaximize();
}

function tile(window, right) {
    unmaximize(window);
    Main.activateWindow(window);
    const area = window.get_work_area_current_monitor();
    const half = Math.floor(area.width / 2);
    window.move_resize_frame(true, area.x + (right ? half : 0), area.y, half, area.height);
}

const ACTIONS = {
    focus: window => Main.activateWindow(window),
    minimize: window => window.minimize(),
    maximize: window => {
        Main.activateWindow(window);
        if (Meta.MaximizeFlags && window.get_maximized)
            window.maximize(Meta.MaximizeFlags.BOTH);
        else
            window.maximize();
    },
    restore: window => {
        Main.activateWindow(window);
        unmaximize(window);
    },
    left_half: window => tile(window, false),
    right_half: window => tile(window, true),
    close: window => window.delete(global.get_current_time()),
};

function screenshot() {
    const pictures = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_PICTURES) ?? GLib.get_home_dir();
    const folder = GLib.build_filenamev([pictures, 'Screenshots']);
    GLib.mkdir_with_parents(folder, 0o755);
    const time = GLib.DateTime.new_now_local().format('%Y-%m-%d %H-%M-%S');
    const path = GLib.build_filenamev([folder, `Screenshot From ${time}.png`]);
    const stream = Gio.File.new_for_path(path).create(Gio.FileCreateFlags.PRIVATE, null);
    return new Promise(resolve => {
        new Shell.Screenshot().screenshot(false, stream, (source, result) => {
            try {
                source.screenshot_finish(result);
                stream.close(null);
                resolve(`Saved ${path}`);
            } catch (e) {
                resolve(`Error: ${e.message}`);
            }
        });
    });
}

// Commits text like the on-screen keyboard. Key events lose what the layout does not have.
function typeText(text) {
    if (!Main.inputMethod?.currentFocus)
        return 'Error: no text field accepts input.';
    Main.inputMethod.commit(text);
    return 'Typed';
}

// Replaces the clipboard and returns its previous text, so that it can be put back.
function swapClipboard(text) {
    const clipboard = St.Clipboard.get_default();
    return new Promise(resolve => clipboard.get_text(St.ClipboardType.CLIPBOARD, (_clipboard, old) => {
        clipboard.set_text(St.ClipboardType.CLIPBOARD, text);
        resolve(old ?? '');
    }));
}

function readClipboard() {
    return new Promise(resolve => St.Clipboard.get_default().get_text(
        St.ClipboardType.CLIPBOARD, (_clipboard, text) => resolve(text ?? '')));
}

// GNOME 49 moved this from the settings service to the shell.
function brightness(percent) {
    const scale = Main.brightnessManager?.globalScale;
    if (!scale)
        return 'Error: the brightness of this screen cannot be changed from here.';
    if (percent)
        scale.value = Math.min(100, Math.max(1, percent)) / 100;
    return `Brightness: ${Math.round(scale.value * 100)}%`;
}

let attentionId = null;
let attentionTimer = null;

export function stopExpectingWindow() {
    if (attentionId)
        global.display.disconnect(attentionId);
    if (attentionTimer)
        GLib.source_remove(attentionTimer);
    attentionId = attentionTimer = null;
}

// GNOME only announces windows that a background service opens. The user asked for this one.
function expectWindow() {
    stopExpectingWindow();
    attentionId = global.display.connect('window-demands-attention', (_display, window) => {
        Main.activateWindow(window);
    });
    attentionTimer = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, 10, () => {
        attentionTimer = null;
        stopExpectingWindow();
        return GLib.SOURCE_REMOVE;
    });
    return 'Done';
}

// Returns a string, or a promise of one.
export function manageWindows(action, id = null, text = '') {
    try {
        if (action === 'type_text')
            return typeText(text);
        if (action === 'expect_window')
            return expectWindow();
        if (action === 'read_clipboard')
            return readClipboard();
        if (action === 'write_clipboard') {
            St.Clipboard.get_default().set_text(St.ClipboardType.CLIPBOARD, text);
            return 'Copied';
        }
        if (action === 'swap_clipboard')
            return swapClipboard(text);
        if (action === 'screenshot')
            return screenshot();
        if (action === 'brightness')
            return brightness(id);
        if (action === 'list')
            return openWindows().map(describe).join('\n') || 'No windows are open.';
        const workspaces = global.workspace_manager;
        if (action === 'workspace') {
            const workspace = id > 0 ? workspaces.get_workspace_by_index(id - 1) : null;
            if (!workspace)
                return `Error: there are ${workspaces.get_n_workspaces()} workspaces.`;
            workspace.activate(global.get_current_time());
            return `Switched to workspace ${id}.`;
        }
        if (action === 'minimize' && !id) {
            openWindows(workspaces.get_active_workspace()).forEach(window => window.minimize());
            return 'Minimized every window here.';
        }
        const window = openWindows().find(candidate => candidate.get_id() === id);
        if (!window || !ACTIONS[action])
            return 'Error: no such window. List them again.';
        ACTIONS[action](window);
        return `Done: ${action} ${window.get_title() ?? ''}`;
    } catch (e) {
        return `Error: ${e.message}`;
    }
}
