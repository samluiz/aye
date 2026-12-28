#!/usr/bin/env bash
# GNOME Shell only learns about a new extension at login, so `gnome-extensions enable`
# fails right after the first install. Writing the setting makes it start at login.
set -euo pipefail

UUID="aye@samluiz.com"
gnome-extensions enable "${UUID}" 2>/dev/null && exit 0
command -v gsettings >/dev/null 2>&1 || exit 0

current="$(gsettings get org.gnome.shell enabled-extensions)"
case "${current}" in
  *"'${UUID}'"*) ;;
  "@as []" | "[]") gsettings set org.gnome.shell enabled-extensions "['${UUID}']" ;;
  *) gsettings set org.gnome.shell enabled-extensions "${current%]}, '${UUID}']" ;;
esac
