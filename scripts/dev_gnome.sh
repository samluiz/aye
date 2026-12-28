#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_DIR="$(dirname "$SCRIPT_DIR")"

echo "[aye] Dev setup: installing extension + starting backend..."

# Install extension
bash "${SCRIPT_DIR}/install_gnome_extension.sh"

# Install/restart backend service
bash "${SCRIPT_DIR}/install_backend_service.sh"

echo ""
echo "[aye] Development environment ready."
echo ""
echo "Backend logs: journalctl --user -u aye.service -f"
echo "Extension logs: journalctl /usr/bin/gnome-shell -f | grep -i aye"
echo "Restart backend: systemctl --user restart aye.service"
echo ""
echo "After restarting GNOME Shell (log out/in),"
echo "press Ctrl+Space to activate Aye."
