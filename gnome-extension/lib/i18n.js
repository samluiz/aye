// Interface language. The catalog is a normal gettext one, but it is read here: gettext itself
// follows the locale of the whole GNOME Shell, so it could not obey this extension's setting.

import Gio from 'gi://Gio';
import GLib from 'gi://GLib';

export const AUTOMATIC = 'auto';
export const INTERFACE_LANGUAGES = [AUTOMATIC, 'pt', 'en'];
const CATALOGS = {pt: 'pt_BR'};

let translations = new Map();

export const _ = text => translations.get(text) ?? text;
// Marks a text that is translated later, when it is shown.
export const N_ = text => text;
// Replaces {name} in a translated text.
export const fill = (text, values) => text.replace(/\{(\w+)\}/g, (whole, name) => values[name] ?? whole);

export function readCatalog(bytes) {
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const little = view.getUint32(0, true) === 0x950412de;
    const number = offset => view.getUint32(offset, little);
    const decoder = new TextDecoder();
    const text = entry => decoder.decode(bytes.subarray(number(entry + 4), number(entry + 4) + number(entry)));
    const found = new Map();
    for (let i = 0; i < number(8); i++) {
        const original = text(number(12) + i * 8);
        if (original)
            found.set(original, text(number(16) + i * 8));
    }
    return found;
}

export function resolveLanguage(choice, systemLanguages) {
    if (choice === 'pt' || choice === 'en')
        return choice;
    const known = systemLanguages.map(name => name.slice(0, 2)).find(name => name === 'pt' || name === 'en');
    return known ?? 'en';
}

// Loads the language chosen in Preferences and returns it.
export function loadLanguage(settings, extensionPath) {
    const language = resolveLanguage(settings.get_string('interface-language'), GLib.get_language_names());
    translations = new Map();
    if (CATALOGS[language]) {
        try {
            const path = GLib.build_filenamev(
                [extensionPath, 'locale', CATALOGS[language], 'LC_MESSAGES', 'aye.mo']);
            const [, bytes] = Gio.File.new_for_path(path).load_contents(null);
            translations = readCatalog(bytes);
        } catch (e) {
            log(`[aye] translations error: ${e}`);
        }
    }
    return language;
}
