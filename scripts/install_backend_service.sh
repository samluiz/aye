#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(dirname "$SCRIPT_DIR")"
DEFAULT_VENV_BIN="${HOME}/.local/share/aye/venv/bin/aye"

# Resolve the aye command
AYE=""
if [ -n "${AYE_BIN:-}" ] && [ -x "${AYE_BIN}" ]; then
  AYE="${AYE_BIN}"
elif [ -x "${REPO_DIR}/.venv/bin/aye" ]; then
  AYE="${REPO_DIR}/.venv/bin/aye"
elif [ -x "${DEFAULT_VENV_BIN}" ]; then
  AYE="${DEFAULT_VENV_BIN}"
elif command -v aye &>/dev/null; then
  AYE=$(command -v aye)
else
  echo "[aye] ERROR: aye command not found"
  echo "[aye] Run ./install.sh to install Aye."
  exit 1
fi

echo "[aye] Installing systemd user service..."
echo "[aye] Using aye: ${AYE}"

SERVICE_DIR="${HOME}/.config/systemd/user"
mkdir -p "${SERVICE_DIR}"

# User services do not source shell profiles. Resolve version-manager symlinks
# while the installing shell can still see Codex and its Node interpreter.
SERVICE_PATH="/usr/local/bin:/usr/bin:/bin"
for tool in agy claude opencode node codex; do
  if executable="$(type -P "$tool")"; then
    directory="$(cd -P "$(dirname "$executable")" && pwd -P)"
    if [[ "$directory" =~ ^/[a-zA-Z0-9_./@+-]+$ && ":${SERVICE_PATH}:" != *":$directory:"* ]]; then
      SERVICE_PATH="$directory:${SERVICE_PATH}"
    fi
  fi
done

cat > "${SERVICE_DIR}/aye.service" << SERVICEEOF
[Unit]
Description=Aye backend service
After=graphical-session.target

[Service]
Type=simple
WorkingDirectory=%h
ExecStart=${AYE} server
Restart=on-failure
RestartSec=2
Environment=PYTHONUNBUFFERED=1
Environment=AYE_SERVICE=1
Environment="PATH=${SERVICE_PATH}:%h/.local/bin"

[Install]
WantedBy=default.target
SERVICEEOF

systemctl --user daemon-reload
systemctl --user enable aye.service
systemctl --user restart aye.service

echo ""
echo "[aye] Service installed and running."
echo "[aye] Status: systemctl --user status aye.service --no-pager"
echo "[aye] Logs: journalctl --user -u aye.service -f"
