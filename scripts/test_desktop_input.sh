#!/usr/bin/env bash
# Exercise compositor input with synthetic data in a disposable GNOME session.
set -euo pipefail
cd "$(dirname "$0")/.."
user_site="$(/usr/bin/python -m site --user-site)"

exec timeout 50s bwrap --unshare-all --die-with-parent --new-session \
  --ro-bind /usr /usr --dir /etc --ro-bind-try /etc/fonts /etc/fonts \
  --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib64 /lib64 \
  --dev /dev --proc /proc --tmpfs /tmp --tmpfs /run --tmpfs /var \
  --ro-bind "$PWD/src" /work/src --ro-bind "$PWD/scripts" /work/scripts \
  --ro-bind-try "$user_site" /python-packages \
  --chdir /work --clearenv --setenv PATH /usr/bin --setenv HOME /tmp/home \
  --setenv XDG_RUNTIME_DIR /tmp/runtime --setenv XDG_SESSION_TYPE wayland \
  --setenv XDG_CURRENT_DESKTOP GNOME --setenv LIBGL_ALWAYS_SOFTWARE 1 \
  --setenv GSETTINGS_BACKEND keyfile --setenv PYTHONPATH /work/src:/python-packages \
  --setenv LANGUAGE C --setenv GDK_BACKEND wayland --setenv GTK_A11Y atspi \
  --setenv XDG_DATA_DIRS /tmp/data:/usr/share --setenv GSK_RENDERER cairo \
  --setenv GST_DEBUG 2 --setenv GST_DEBUG_FILE /tmp/gstreamer.log \
  --setenv WAYLAND_DISPLAY wayland-0 -- bash -eu -c '
    mkdir -m700 "$HOME" "$XDG_RUNTIME_DIR"
    printf "root:x:0:0:root:/root:/bin/sh\ntest:x:%s:%s:Test:/tmp/home:/bin/sh\n" "$(id -u)" "$(id -g)" >/etc/passwd
    dbus-uuidgen >/etc/machine-id
    mkdir -p /tmp/data/gnome-shell/modes
    printf "%s\n" "{\"parentMode\":\"user\",\"hasOverview\":false,\"showWelcomeDialog\":false}" >/tmp/data/gnome-shell/modes/input-test.json
    exec dbus-run-session -- bash -eu -c "$1"
  ' _ '
    export DBUS_SYSTEM_BUS_ADDRESS=$DBUS_SESSION_BUS_ADDRESS
    dbus-update-activation-environment DBUS_SYSTEM_BUS_ADDRESS
    trap '\''status=$?; if ((status)); then
      for log in /tmp/{gnome,target,pipewire,wireplumber,gstreamer}.log; do
        if [[ -f "$log" ]]; then tail -60 "$log" >&2; fi
      done
    fi'\'' EXIT
    pipewire >/tmp/pipewire.log 2>&1 &
    pipewire_pid=$!
    until test -S "$XDG_RUNTIME_DIR/pipewire-0"; do
      kill -0 "$pipewire_pid"
      sleep .1
    done
    wireplumber >/tmp/wireplumber.log 2>&1 &
    gnome-shell --mode=input-test --wayland --no-x11 --headless --virtual-monitor 1280x800 >/tmp/gnome.log 2>&1 &
    shell=$!
    until test -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" && grep -q "GNOME Shell started" /tmp/gnome.log; do
      kill -0 "$shell"
      sleep .1
    done
    gjs -m scripts/test_desktop_input_target.js >/tmp/target.log 2>&1 &
    python scripts/test_desktop_input.py
  '
