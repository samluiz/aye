#!/usr/bin/env bash
set -euo pipefail

# One-command plug-and-play installer for vox2ai (works via curl | bash or locally)

VOX2AI_REPO="${VOX2AI_REPO:-samluiz/vox2ai}"
VOX2AI_REF="${VOX2AI_REF:-main}"
VOX2AI_HOME="${VOX2AI_HOME:-${HOME}/.local/share/vox2ai}"
TMP_DIR=""

cleanup() {
  if [ -n "${TMP_DIR}" ] && [ -d "${TMP_DIR}" ]; then
    rm -rf "${TMP_DIR}"
  fi
}
trap cleanup EXIT

if ! command -v python3 >/dev/null 2>&1; then
  echo "[vox2ai] ERROR: python3 is required (Python >= 3.11)."
  exit 1
fi

if ! python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'; then
  echo "[vox2ai] ERROR: Python >= 3.11 is required (found $(python3 --version))."
  exit 1
fi

# Detect local checkout vs remote pipe (curl ... | bash)
LOCAL_REPO=0
SRC_DIR=""
SCRIPT_SOURCE="${BASH_SOURCE[0]:-}"
if [ -n "${SCRIPT_SOURCE}" ] && [ -f "${SCRIPT_SOURCE}" ]; then
  CANDIDATE_DIR="$(cd "$(dirname "${SCRIPT_SOURCE}")" && pwd)"
  if [ -f "${CANDIDATE_DIR}/pyproject.toml" ] && [ -f "${CANDIDATE_DIR}/gnome-extension/metadata.json" ]; then
    LOCAL_REPO=1
    SRC_DIR="${CANDIDATE_DIR}"
  fi
fi

if [ "${LOCAL_REPO}" -eq 0 ]; then
  TMP_DIR="$(mktemp -d)"
  SRC_DIR="${TMP_DIR}/vox2ai"
  mkdir -p "${SRC_DIR}"
  ARCHIVE_URL="${VOX2AI_ARCHIVE_URL:-https://github.com/${VOX2AI_REPO}/archive/${VOX2AI_REF}.tar.gz}"

  echo "[vox2ai] Downloading ${VOX2AI_REPO} (${VOX2AI_REF})..."
  if command -v curl >/dev/null 2>&1 && command -v tar >/dev/null 2>&1; then
    curl -fsSL "${ARCHIVE_URL}" | tar -xz --strip-components=1 -C "${SRC_DIR}"
  elif command -v wget >/dev/null 2>&1 && command -v tar >/dev/null 2>&1; then
    wget -qO- "${ARCHIVE_URL}" | tar -xz --strip-components=1 -C "${SRC_DIR}"
  elif command -v git >/dev/null 2>&1; then
    git clone --depth 1 --branch "${VOX2AI_REF}" "https://github.com/${VOX2AI_REPO}.git" "${SRC_DIR}"
  else
    echo "[vox2ai] ERROR: curl + tar (or git) is required to download vox2ai."
    exit 1
  fi
fi

echo "[vox2ai] Installing Python package..."
if [ "${LOCAL_REPO}" -eq 1 ] && [ -x "${SRC_DIR}/.venv/bin/pip" ]; then
  VENV_DIR="${SRC_DIR}/.venv"
  "${VENV_DIR}/bin/pip" install --quiet -e "${SRC_DIR}"
else
  VENV_DIR="${VOX2AI_HOME}/venv"
  if [ ! -x "${VENV_DIR}/bin/python" ]; then
    mkdir -p "${VOX2AI_HOME}"
    if ! python3 -m venv "${VENV_DIR}"; then
      echo "[vox2ai] ERROR: Failed to create virtualenv. On Debian/Ubuntu, install python3-venv:"
      echo "  sudo apt install python3-venv"
      exit 1
    fi
  fi

  "${VENV_DIR}/bin/pip" install --quiet --upgrade pip
  if [ "${LOCAL_REPO}" -eq 1 ]; then
    "${VENV_DIR}/bin/pip" install --quiet -e "${SRC_DIR}"
  else
    "${VENV_DIR}/bin/pip" install --quiet "${SRC_DIR}"
  fi

  mkdir -p "${HOME}/.local/bin"
  ln -sf "${VENV_DIR}/bin/vox2ai" "${HOME}/.local/bin/vox2ai"
fi

VOX2AI_BIN="${VENV_DIR}/bin/vox2ai"

echo "[vox2ai] Preparing speech recognition and voice (about 1 GB, first time only)..."
"${VENV_DIR}/bin/python" -c "from vox2ai import speech, stt; stt.load_model(); speech.prepare()" \
  || echo "[vox2ai] Could not prepare speech now. It will be retried when needed."

echo ""
VOX2AI_BIN="${VOX2AI_BIN}" bash "${SRC_DIR}/scripts/install_backend_service.sh"

echo ""
bash "${SRC_DIR}/scripts/install_gnome_extension.sh"

if command -v gnome-extensions >/dev/null 2>&1; then
  gnome-extensions enable vox2ai@samluiz.com 2>/dev/null || true
fi

echo ""
echo "[vox2ai] Running health check..."
"${VOX2AI_BIN}" doctor || true

echo ""
if [[ ":${PATH}:" != *":${HOME}/.local/bin:"* ]] && [ -L "${HOME}/.local/bin/vox2ai" ]; then
  echo "[vox2ai] Note: Add ~/.local/bin to your PATH to run 'vox2ai' directly in the terminal."
fi
echo "[vox2ai] Done! On GNOME Wayland, log out and back in once to load the extension."
echo "[vox2ai] Then press Ctrl+Space (or click the top-bar dot) to start."
