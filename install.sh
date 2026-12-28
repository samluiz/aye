#!/usr/bin/env bash
set -euo pipefail

# One-command plug-and-play installer for Aye (works via curl | bash or locally)

AYE_REPO="${AYE_REPO:-samluiz/aye}"
AYE_REF="${AYE_REF:-main}"
AYE_HOME="${AYE_HOME:-${HOME}/.local/share/aye}"
TMP_DIR=""

cleanup() {
  if [ -n "${TMP_DIR}" ] && [ -d "${TMP_DIR}" ]; then
    rm -rf "${TMP_DIR}"
  fi
}
trap cleanup EXIT

if ! command -v python3 >/dev/null 2>&1; then
  echo "[aye] ERROR: python3 is required (Python >= 3.11)."
  exit 1
fi

if ! python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'; then
  echo "[aye] ERROR: Python >= 3.11 is required (found $(python3 --version))."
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
  SRC_DIR="${TMP_DIR}/aye"
  mkdir -p "${SRC_DIR}"
  ARCHIVE_URL="${AYE_ARCHIVE_URL:-https://github.com/${AYE_REPO}/archive/${AYE_REF}.tar.gz}"

  echo "[aye] Downloading ${AYE_REPO} (${AYE_REF})..."
  if command -v curl >/dev/null 2>&1 && command -v tar >/dev/null 2>&1; then
    curl -fsSL "${ARCHIVE_URL}" | tar -xz --strip-components=1 -C "${SRC_DIR}"
  elif command -v wget >/dev/null 2>&1 && command -v tar >/dev/null 2>&1; then
    wget -qO- "${ARCHIVE_URL}" | tar -xz --strip-components=1 -C "${SRC_DIR}"
  elif command -v git >/dev/null 2>&1; then
    git clone --depth 1 --branch "${AYE_REF}" "https://github.com/${AYE_REPO}.git" "${SRC_DIR}"
  else
    echo "[aye] ERROR: curl + tar (or git) is required to download Aye."
    exit 1
  fi
fi

echo "[aye] Installing Python package..."
if [ "${LOCAL_REPO}" -eq 1 ] && [ -x "${SRC_DIR}/.venv/bin/pip" ]; then
  VENV_DIR="${SRC_DIR}/.venv"
  "${VENV_DIR}/bin/pip" install --quiet -e "${SRC_DIR}"
else
  VENV_DIR="${AYE_HOME}/venv"
  if [ ! -x "${VENV_DIR}/bin/python" ]; then
    mkdir -p "${AYE_HOME}"
    if ! python3 -m venv "${VENV_DIR}"; then
      echo "[aye] ERROR: Failed to create virtualenv. On Debian/Ubuntu, install python3-venv:"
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
  ln -sf "${VENV_DIR}/bin/aye" "${HOME}/.local/bin/aye"
fi

AYE_BIN="${VENV_DIR}/bin/aye"

# First, so that nothing creates default files where the old ones belong.
bash "${SRC_DIR}/scripts/migrate_from_vox2ai.sh"

echo "[aye] Preparing speech recognition and voice (about 1 GB, first time only)..."
"${VENV_DIR}/bin/python" -c "from aye import speech, stt; stt.load_model(); speech.prepare()" \
  || echo "[aye] Could not prepare speech now. It will be retried when needed."

echo ""
AYE_BIN="${AYE_BIN}" bash "${SRC_DIR}/scripts/install_backend_service.sh"

echo ""
bash "${SRC_DIR}/scripts/install_gnome_extension.sh"

bash "${SRC_DIR}/scripts/enable_gnome_extension.sh" || true

echo ""
echo "[aye] Running health check..."
"${AYE_BIN}" doctor || true

echo ""
if [[ ":${PATH}:" != *":${HOME}/.local/bin:"* ]] && [ -L "${HOME}/.local/bin/aye" ]; then
  echo "[aye] Note: Add ~/.local/bin to your PATH to run 'aye' directly in the terminal."
fi
echo "[aye] Done! On GNOME Wayland, log out and back in once to load the extension."
echo "[aye] Then press Ctrl+Space (or click the top-bar dot) to start."
