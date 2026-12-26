#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(dirname "$SCRIPT_DIR")"
DEFAULT_VENV_BIN="${HOME}/.local/share/vox2ai/venv/bin/vox2ai"

# Resolve vox2ai command
VOX2AI=""
if [ -n "${VOX2AI_BIN:-}" ] && [ -x "${VOX2AI_BIN}" ]; then
  VOX2AI="${VOX2AI_BIN}"
elif [ -x "${REPO_DIR}/.venv/bin/vox2ai" ]; then
  VOX2AI="${REPO_DIR}/.venv/bin/vox2ai"
elif [ -x "${DEFAULT_VENV_BIN}" ]; then
  VOX2AI="${DEFAULT_VENV_BIN}"
elif command -v vox2ai &>/dev/null; then
  VOX2AI=$(command -v vox2ai)
else
  echo "[vox2ai] ERROR: vox2ai command not found"
  echo "[vox2ai] Run ./install.sh to install vox2ai."
  exit 1
fi

echo "[vox2ai] Installing systemd user service..."
echo "[vox2ai] Using vox2ai: ${VOX2AI}"

SERVICE_DIR="${HOME}/.config/systemd/user"
mkdir -p "${SERVICE_DIR}"

# User services do not source shell profiles. Resolve version-manager symlinks
# while the installing shell can still see Codex and its Node interpreter.
SERVICE_PATH="/usr/local/bin:/usr/bin:/bin"
for tool in piper agy claude opencode node codex; do
  if executable="$(type -P "$tool")"; then
    directory="$(cd -P "$(dirname "$executable")" && pwd -P)"
    if [[ "$directory" =~ ^/[a-zA-Z0-9_./@+-]+$ && ":${SERVICE_PATH}:" != *":$directory:"* ]]; then
      SERVICE_PATH="$directory:${SERVICE_PATH}"
    fi
  fi
done

cat > "${SERVICE_DIR}/vox2ai.service" << SERVICEEOF
[Unit]
Description=vox2ai backend service
After=graphical-session.target

[Service]
Type=simple
WorkingDirectory=%h
ExecStart=${VOX2AI} server
Restart=on-failure
RestartSec=2
Environment=PYTHONUNBUFFERED=1
Environment=VOX2AI_SERVICE=1
Environment="PATH=${SERVICE_PATH}:%h/.local/bin"

[Install]
WantedBy=default.target
SERVICEEOF

systemctl --user daemon-reload
systemctl --user enable vox2ai.service
systemctl --user restart vox2ai.service

echo ""
echo "[vox2ai] Service installed and running."
echo "[vox2ai] Status: systemctl --user status vox2ai.service --no-pager"
echo "[vox2ai] Logs: journalctl --user -u vox2ai.service -f"
