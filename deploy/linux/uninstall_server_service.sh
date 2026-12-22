#!/usr/bin/env bash
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "[ERROR] Run as root: sudo bash deploy/linux/uninstall_server_service.sh"
  exit 1
fi

systemctl stop aegis-server.service 2>/dev/null || true
systemctl disable aegis-server.service 2>/dev/null || true
rm -f /etc/systemd/system/aegis-server.service
systemctl daemon-reload
echo "[OK] aegis-server.service stopped and uninstalled."
