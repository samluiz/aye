import Clutter from 'gi://Clutter';
import GLib from 'gi://GLib';
import Pango from 'gi://Pango';
import St from 'gi://St';

import {_} from '../i18n.js';
import {
    escapeMarkup,
    inlineToMarkup,
    isCommandLanguage,
    parseMarkdown,
} from '../markdown/parseMarkdown.js';

function vbox(spacing = 0, styleClass = '') {
    return new St.Widget({
        layout_manager: new Clutter.BoxLayout({
            orientation: Clutter.Orientation.VERTICAL,
            spacing,
        }),
        style_class: styleClass,
    });
}

function hbox(spacing = 0, styleClass = '') {
    return new St.Widget({
        layout_manager: new Clutter.BoxLayout({spacing}),
        style_class: styleClass,
    });
}

function wrapLabel(label, wrapMode = Pango.WrapMode.WORD_CHAR) {
    const ct = label.clutter_text;
    ct.set_line_wrap(true);
    ct.set_line_wrap_mode(wrapMode);
    ct.set_ellipsize(Pango.EllipsizeMode.NONE);
    label.x_expand = true;
    return label;
}

function markupLabel(markup, styleClass) {
    const label = new St.Label({style_class: styleClass});
    wrapLabel(label);
    label.clutter_text.set_markup(markup);
    return label;
}

function plainLabel(text, styleClass, wrapMode = Pango.WrapMode.WORD_CHAR) {
    const label = new St.Label({text, style_class: styleClass});
    wrapLabel(label, wrapMode);
    return label;
}

function button(label, cb, flashLabel = _('Copied')) {
    const actor = new St.Button({
        label,
        style_class: 'aye-code-copy-button',
        can_focus: true,
        reactive: true,
        track_hover: true,
    });
    actor.connect('clicked', () => {
        try {
            cb();
            const original = actor.label || label;
            actor.label = flashLabel;
            GLib.timeout_add(GLib.PRIORITY_DEFAULT, 1200, () => {
                try {
                    actor.label = original;
                } catch (e) {
                }
                return false;
            });
        } catch (e) {
            log(`[aye] code copy error: ${e}`);
        }
    });
    return actor;
}

export function renderMarkdown(parent, markdown, options = {}) {
    const onCopy = options.onCopy || (() => {});
    const onExplainCommand = options.onExplainCommand || (() => {});
    const onRunCommand = options.onRunCommand || (() => {});
    let blocks;
    try {
        blocks = parseMarkdown(markdown);
    } catch (e) {
        log(`[aye] markdown parse error: ${e}`);
        parent.add_child(plainLabel(String(markdown || ''), 'aye-markdown-paragraph'));
        return;
    }

    if (blocks.length === 0) {
        parent.add_child(plainLabel('', 'aye-markdown-paragraph'));
        return;
    }

    for (const block of blocks) {
        try {
            if (block.type === 'code_block') {
                parent.add_child(renderCodeBlock(
                    block.language,
                    block.code,
                    onCopy,
                    onExplainCommand,
                    onRunCommand
                ));
            } else if (block.type === 'list') {
                parent.add_child(renderList(block));
            } else if (block.type === 'paragraph') {
                parent.add_child(markupLabel(inlineToMarkup(block.text), 'aye-markdown-paragraph'));
            }
        } catch (e) {
            log(`[aye] markdown block render error: ${e}`);
            parent.add_child(plainLabel(block.text || block.code || '', 'aye-markdown-paragraph'));
        }
    }
}

export function renderCodeBlock(
    language,
    code,
    onCopy,
    onExplainCommand = () => {},
    onRunCommand = () => {}
) {
    const card = vbox(6, 'aye-code-block');
    const header = hbox(8, 'aye-code-header');
    const lang = String(language || '').trim();
    const isCommand = isCommandLanguage(lang);

    header.add_child(new St.Label({
        text: lang || (isCommand ? _('command') : _('code')),
        style_class: 'aye-code-language',
        y_align: Clutter.ActorAlign.CENTER,
    }));
    header.add_child(new St.Widget({x_expand: true}));
    header.add_child(button(
        isCommand ? _('Copy command') : _('Copy code'),
        () => onCopy(String(code || ''), isCommand ? _('Command copied') : _('Code copied'))
    ));
    card.add_child(header);

    const label = plainLabel(String(code || ''), 'aye-code-text', Pango.WrapMode.CHAR);
    card.add_child(label);
    if (isCommand) {
        const actions = hbox(6, 'aye-command-card-actions');
        actions.add_child(button(_('Explain'), () => onExplainCommand(String(code || '')), _('Explaining')));
        actions.add_child(button(_('Run'), () => onRunCommand(String(code || '')), _('Approval')));
        card.add_child(actions);
    }
    return card;
}

function renderList(block) {
    const box = vbox(4, 'aye-markdown-list');
    const items = block.items || [];
    for (let i = 0; i < items.length; i++) {
        const row = hbox(6, 'aye-markdown-list-row');
        row.add_child(new St.Label({
            text: block.ordered ? `${i + 1}.` : '•',
            style_class: 'aye-markdown-list-marker',
            y_align: Clutter.ActorAlign.START,
        }));
        row.add_child(markupLabel(inlineToMarkup(items[i]), 'aye-markdown-list-item'));
        box.add_child(row);
    }
    return box;
}

export function escapedPlainMarkup(text) {
    return escapeMarkup(text);
}
