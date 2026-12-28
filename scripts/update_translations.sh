#!/usr/bin/env bash
# Collects the texts of the interface in po/, and compiles the translations for the backend and
# the extension. Needs gettext. Run it after changing a text or a translation.
set -euo pipefail
cd "$(dirname "$0")/.."

errors=(AyeError ConfigError AudioError TranscriptionError LLMError CommandExecutionError AgentError NoSpeechError)
keywords=(--keyword --keyword=T:1 --keyword=_:1 --keyword=N_:1)
for name in "${errors[@]}"; do keywords+=("--keyword=$name:1"); done
extract=(xgettext --from-code=UTF-8 --add-comments=Translators --no-wrap --add-location=file --sort-by-file
    --package-name=aye "${keywords[@]}")

pot=$(mktemp --suffix=.pot)
trap 'rm -f "$pot"' EXIT
git ls-files -co --exclude-standard 'src/aye/*.py' | xargs "${extract[@]}" --language=Python -o "$pot"
git ls-files -co --exclude-standard 'gnome-extension/*.js' | xargs "${extract[@]}" --language=JavaScript -j -o "$pot"
# Dates only make noise in the diffs.
sed -i '/^"POT-Creation-Date:/d; s/^"Content-Type: .*/"Content-Type: text\/plain; charset=UTF-8\\n"/' "$pot"

for po in po/*.po; do
    language=$(basename "$po" .po)
    msgmerge --quiet --update --backup=none --no-fuzzy-matching --no-wrap "$po" "$pot"
    msgattrib --no-obsolete --no-wrap -o "$po" "$po"
    for root in src/aye gnome-extension; do
        mkdir -p "$root/locale/$language/LC_MESSAGES"
        msgfmt --check --no-hash -o "$root/locale/$language/LC_MESSAGES/aye.mo" "$po"
    done
    msgfmt --statistics -o /dev/null "$po"
done
