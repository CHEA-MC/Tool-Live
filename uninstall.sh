#!/usr/bin/env bash
#
# uninstall.sh - Removes the systemd service and (optionally) the
# virtual environment / runtime data for the YouTube -> Facebook Live
# Manager. Does NOT delete your project source files.
#
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVICE_NAME="youtube-facebook-live"
SERVICE_PATH="/etc/systemd/system/${SERVICE_NAME}.service"

log()  { echo -e "\033[1;36m[uninstall]\033[0m $*"; }

if systemctl list-unit-files | grep -q "${SERVICE_NAME}.service"; then
    log "Stopping and disabling systemd service..."
    sudo systemctl stop "${SERVICE_NAME}" || true
    sudo systemctl disable "${SERVICE_NAME}" || true
    sudo rm -f "${SERVICE_PATH}"
    sudo systemctl daemon-reload
    log "systemd service removed."
else
    log "systemd service not installed, skipping."
fi

read -r -p "Remove the Python virtual environment (venv/)? [y/N] " remove_venv
if [[ "${remove_venv}" =~ ^[Yy]$ ]]; then
    rm -rf "${APP_DIR}/venv"
    log "Virtual environment removed."
fi

read -r -p "Remove runtime data (database, logs, profiles, backups)? [y/N] " remove_data
if [[ "${remove_data}" =~ ^[Yy]$ ]]; then
    rm -rf "${APP_DIR}/data" "${APP_DIR}/logs" "${APP_DIR}/profiles" "${APP_DIR}/backups"
    log "Runtime data removed."
fi

log "Note: .env (secrets) and config.yaml were left in place. Remove them manually if desired:"
log "  rm -f ${APP_DIR}/.env ${APP_DIR}/config.yaml"

log "Uninstall steps complete."
