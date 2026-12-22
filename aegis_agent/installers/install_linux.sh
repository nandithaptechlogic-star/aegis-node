#!/usr/bin/env bash
set -euo pipefail

echo "=== AegisNode Agent Linux systemd Installer ==="

if [[ "${EUID}" -ne 0 ]]; then
  echo "[ERROR] Run as root: sudo bash installers/install_linux.sh"
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUNDLE_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
SRC_AGENT="${BUNDLE_ROOT}/aegis_agent"
CFG_SRC="${BUNDLE_ROOT}/config/agent.json"
TARGET_DIR="/opt/aegis_agent"

if [[ ! -f "${SRC_AGENT}/agent/main.py" ]]; then
  echo "[ERROR] Cannot locate aegis_agent files in ${SRC_AGENT}"
  exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "[ERROR] python3 is required. Install python3 and python3-venv first."
  exit 1
fi

echo "[1/4] Copying agent to ${TARGET_DIR}..."
mkdir -p "${TARGET_DIR}" /etc/aegis /var/log/aegisnode
cp -r "${SRC_AGENT}/." "${TARGET_DIR}/"

if [[ -f "${CFG_SRC}" ]]; then
  cp "${CFG_SRC}" /etc/aegis/agent.json
  chmod 600 /etc/aegis/agent.json
fi

echo "[2/4] Creating Python virtual environment and installing dependencies..."
python3 -m venv "${TARGET_DIR}/venv"
"${TARGET_DIR}/venv/bin/pip" install --upgrade pip >/dev/null
"${TARGET_DIR}/venv/bin/pip" install -r "${TARGET_DIR}/requirements.txt"

echo "[3/4] Installing systemd unit aegis-agent.service..."
cp "${TARGET_DIR}/aegis-agent.service" /etc/systemd/system/aegis-agent.service
systemctl daemon-reload
systemctl enable aegis-agent.service

echo "[4/4] Starting aegis-agent.service..."
systemctl restart aegis-agent.service
systemctl --no-pager status aegis-agent.service || true

echo "[SUCCESS] AegisNode Agent installed and enabled on boot."
echo "Logs: /var/log/aegisnode/aegis_agent.log or journalctl -u aegis-agent -f"
