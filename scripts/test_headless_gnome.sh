#!/usr/bin/env bash
# Exercise the real extension and backend with a local streaming endpoint.
set -euo pipefail
cd "$(dirname "$0")/.."
python="$(command -v python)"
packages="$("$python" -c 'import os,sys;print(os.pathsep.join(filter(None,sys.path)))')"

# Hide the host session bus, audio devices, displays, home settings and network.
exec timeout 40s bwrap --unshare-net --unshare-pid --die-with-parent \
  --ro-bind / / --dev /dev --proc /proc --tmpfs /tmp --tmpfs /run \
  --clearenv --setenv XDG_RUNTIME_DIR /tmp/rt --setenv XDG_SESSION_TYPE wayland \
  --setenv XDG_CURRENT_DESKTOP GNOME --setenv LIBGL_ALWAYS_SOFTWARE 1 \
  --setenv GSETTINGS_BACKEND keyfile --setenv PATH /usr/bin --setenv HOME /tmp \
  --setenv PYTHONPATH "$PWD/src:$packages" -- bash -eu -c '
    mkdir -m700 /tmp/rt
    mkdir -p /tmp/.local/share/gnome-shell/extensions
    cp -r gnome-extension /tmp/.local/share/gnome-shell/extensions/vox2ai@samluiz.com
    exec dbus-run-session -- bash -eu -c "$1" _ "$2"
  ' _ '
    export DBUS_SYSTEM_BUS_ADDRESS=$DBUS_SESSION_BUS_ADDRESS WAYLAND_DISPLAY=wayland-0
    dbus-update-activation-environment WAYLAND_DISPLAY DBUS_SYSTEM_BUS_ADDRESS
    gsettings set org.gnome.shell enabled-extensions "[\"vox2ai@samluiz.com\"]"
    "$1" scripts/headless_backend.py &
    backend=$!
    until test -s /tmp/rt/vox2ai/token; do kill -0 "$backend"; sleep .1; done
    gnome-shell --wayland --no-x11 --headless --virtual-monitor 1280x800 >/tmp/log 2>&1 &
    shell=$!
    for attempt in {1..100}; do
      if grep -Fq "SMOKE complete" /tmp/log; then break; fi
      kill -0 "$shell" || break
      sleep .2
    done
    grep -E "SMOKE|vox2ai|JS ERROR|CRITICAL" /tmp/log || true
    grep -Fq "SMOKE delta" /tmp/log
    grep -Fq "SMOKE complete" /tmp/log
    ! grep -Eq "JS ERROR|CRITICAL|\\[vox2ai\\].*error" /tmp/log
  ' "$python"
