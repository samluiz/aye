#!/usr/bin/env bash
# Moves an installation made under the old name (vox2ai) to Aye.
# Safe to run again. API keys move from the keyring when Aye first reads them.
set -euo pipefail

CONFIG="${XDG_CONFIG_HOME:-${HOME}/.config}"
STATE="${XDG_STATE_HOME:-${HOME}/.local/state}"
OLD_UUID="vox2ai@samluiz.com"
OLD_EXTENSION="${HOME}/.local/share/gnome-shell/extensions/${OLD_UUID}"
OLD_UNIT="${HOME}/.config/systemd/user/vox2ai.service"
OLD_SCHEMA="${HOME}/.local/share/glib-2.0/schemas/org.gnome.shell.extensions.vox2ai.gschema.xml"
OLD_HOME="${HOME}/.local/share/vox2ai"
OLD_LINK="${HOME}/.local/bin/vox2ai"

if [ -e "${OLD_UNIT}" ]; then
  echo "[aye] Moving from vox2ai..."
  systemctl --user disable --now vox2ai.service 2>/dev/null || true
  rm -f "${OLD_UNIT}"
  systemctl --user daemon-reload || true
fi

# Never overwrite: a file that already exists under the new name wins.
for base in "${CONFIG}" "${STATE}"; do
  [ -d "${base}/vox2ai" ] || continue
  mkdir -p "${base}/aye"
  find "${base}/vox2ai" -mindepth 1 -maxdepth 1 -print0 | while IFS= read -r -d '' item; do
    target="${base}/aye/$(basename "${item}")"
    if [ -e "${target}" ]; then
      echo "[aye] Kept ${item}, because ${target} already exists."
    else
      mv "${item}" "${target}"
    fi
  done
  rmdir "${base}/vox2ai" 2>/dev/null || true
done

if command -v dconf >/dev/null 2>&1; then
  for key in shortcut-enabled activate-shortcut emergency-stop-shortcut backend-port sound-feedback; do
    old="$(dconf read "/org/gnome/shell/extensions/vox2ai/${key}" 2>/dev/null || true)"
    new="$(dconf read "/org/gnome/shell/extensions/aye/${key}" 2>/dev/null || true)"
    if [ -n "${old}" ] && [ -z "${new}" ]; then
      dconf write "/org/gnome/shell/extensions/aye/${key}" "${old}" || true
    fi
  done
fi

if [ -d "${OLD_EXTENSION}" ]; then
  gnome-extensions disable "${OLD_UUID}" 2>/dev/null || true
  rm -rf "${OLD_EXTENSION}"
fi
if [ -e "${OLD_SCHEMA}" ]; then
  rm -f "${OLD_SCHEMA}"
  glib-compile-schemas "$(dirname "${OLD_SCHEMA}")" 2>/dev/null || true
fi

if [ -L "${OLD_LINK}" ] && [[ "$(readlink "${OLD_LINK}")" == "${OLD_HOME}/"* ]]; then
  rm -f "${OLD_LINK}"
fi
# Only what the installer created there.
if [ -f "${OLD_HOME}/venv/pyvenv.cfg" ]; then
  rm -rf "${OLD_HOME}/venv"
  rmdir "${OLD_HOME}" 2>/dev/null || true
fi
