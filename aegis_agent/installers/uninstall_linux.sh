#!/usr/bin/env bash
set -euo pipefail

echo "=== AegisNode Agent Linux Uninstaller ==="
if [[ "${EUID}" -ne 0 ]]; then
  echo "[ERROR] Run as root: sudo bash installers/uninstall_linux.sh"
  exit 1
fi

systemctl stop aegis-agent.service 2>/dev/null || true
systemctl disable aegis-agent.service 2>/dev/null || true
rm -f /etc/systemd/system/aegis-agent.service
systemctl daemon-reload

echo "[OK] aegis-agent.service stopped and removed. (/opt/aegis_agent and /etc/aegis/agent.json preserved; delete manually if desired.)"
