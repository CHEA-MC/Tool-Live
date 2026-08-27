#!/usr/bin/env bash
#
# install.sh - Installer for YouTube -> Facebook Live Manager (Ubuntu 22.04)
#
# Safe to run more than once (idempotent). Does NOT require a desktop
# environment, OBS, or RDP.
#
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_USER="$(id -un)"
VENV_DIR="${APP_DIR}/venv"
SERVICE_SRC="${APP_DIR}/systemd/youtube-facebook-live.service"
SERVICE_DST="/etc/systemd/system/youtube-facebook-live.service"

log()  { echo -e "\033[1;36m[install]\033[0m $*"; }
warn() { echo -e "\033[1;33m[warn]\033[0m $*"; }
err()  { echo -e "\033[1;31m[error]\033[0m $*" >&2; }

log "Target directory: ${APP_DIR}"

# 1. Detect Ubuntu version -----------------------------------------------
if [[ -f /etc/os-release ]]; then
    . /etc/os-release
    log "Detected OS: ${PRETTY_NAME:-unknown}"
    if [[ "${ID:-}" != "ubuntu" ]]; then
        warn "This installer targets Ubuntu 22.04. Detected ID='${ID:-unknown}'. Continuing anyway."
    fi
else
    warn "Could not detect OS (missing /etc/os-release). Continuing anyway."
fi

# 2. Install required apt packages ---------------------------------------
log "Updating apt package index..."
sudo apt-get update -y

log "Installing system packages (python3, venv, pip, ffmpeg, git, curl)..."
sudo apt-get install -y \
    python3 \
    python3-venv \
    python3-pip \
    ffmpeg \
    git \
    curl \
    ca-certificates

# 3. Create Python virtual environment ------------------------------------
if [[ ! -d "${VENV_DIR}" ]]; then
    log "Creating virtual environment at ${VENV_DIR}..."
    python3 -m venv "${VENV_DIR}"
else
    log "Virtual environment already exists, reusing it."
fi

# 4. Install Python dependencies ------------------------------------------
log "Installing Python dependencies..."
"${VENV_DIR}/bin/pip" install --upgrade pip
"${VENV_DIR}/bin/pip" install -r "${APP_DIR}/requirements.txt"

# 5. Install/update yt-dlp -------------------------------------------------
log "Ensuring yt-dlp is up to date..."
"${VENV_DIR}/bin/pip" install --upgrade yt-dlp

# 6. Check FFmpeg -----------------------------------------------------------
if command -v ffmpeg >/dev/null 2>&1; then
    log "FFmpeg found: $(ffmpeg -version | head -n1)"
else
    err "FFmpeg is not available on PATH after installation. Aborting."
    exit 1
fi

# 7. Create directories -----------------------------------------------------
log "Creating data/log/profile directories..."
mkdir -p "${APP_DIR}/data" "${APP_DIR}/logs" "${APP_DIR}/profiles" "${APP_DIR}/backups"

# 8. Set permissions ---------------------------------------------------------
log "Setting restrictive permissions on sensitive paths..."
chmod 700 "${APP_DIR}/data"
touch "${APP_DIR}/logs/app.log" "${APP_DIR}/logs/ffmpeg.log" "${APP_DIR}/logs/error.log"
chmod 600 "${APP_DIR}/logs/"*.log || true

# 9. Create .env ---------------------------------------------------------------
if [[ ! -f "${APP_DIR}/.env" ]]; then
    log "Creating .env from .env.example..."
    cp "${APP_DIR}/.env.example" "${APP_DIR}/.env"
fi
chmod 600 "${APP_DIR}/.env"

# 10. Install systemd service ----------------------------------------------------
log "Preparing systemd unit (optional, for unattended operation)..."
TMP_SERVICE="$(mktemp)"
sed -e "s|__APP_USER__|${APP_USER}|g" \
    -e "s|__APP_DIR__|${APP_DIR}|g" \
    "${SERVICE_SRC}" > "${TMP_SERVICE}"

sudo cp "${TMP_SERVICE}" "${SERVICE_DST}"
rm -f "${TMP_SERVICE}"
sudo systemctl daemon-reload
log "systemd unit installed at ${SERVICE_DST} (not started automatically)."
log "Configure STREAM_SOURCE / FACEBOOK_STREAM_KEY in .env, then:"
log "  sudo systemctl enable --now youtube-facebook-live"

# 11. Run dependency checks -----------------------------------------------------
log "Running final dependency checks..."
"${VENV_DIR}/bin/python3" - <<'PYCHECK'
import importlib
import shutil
import sys

required_modules = ["rich", "psutil", "dotenv", "yaml"]
missing = [m for m in required_modules if importlib.util.find_spec(m) is None]
if missing:
    print(f"MISSING PYTHON MODULES: {missing}")
    sys.exit(1)

for binary in ("ffmpeg", "yt-dlp"):
    if shutil.which(binary) is None:
        print(f"WARNING: '{binary}' not found on PATH (venv/bin should contain yt-dlp).")

print("All core Python dependencies import successfully.")
PYCHECK

log "Installation complete."
echo
echo "Next steps:"
echo "  source venv/bin/activate"
echo "  python3 main.py"
echo
echo "Or without activating the venv:"
echo "  ${VENV_DIR}/bin/python3 ${APP_DIR}/main.py"
