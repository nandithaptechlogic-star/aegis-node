#!/usr/bin/env bash
set -euo pipefail

echo "=== AegisNode Central Server Linux systemd Installer ==="
if [[ "${EUID}" -ne 0 ]]; then
  echo "[ERROR] Run as root: sudo bash deploy/linux/install_server_service.sh"
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
TARGET="/opt/aegis_node"

if ! id -u aegis >/dev/null 2>&1; then
  useradd --system --home "${TARGET}" --shell /usr/sbin/nologin aegis
fi

mkdir -p "${TARGET}" /etc/aegis /var/log/aegisnode
cp -r "${REPO_ROOT}/aegis_server" "${TARGET}/"
cp -r "${REPO_ROOT}/aegis_agent" "${TARGET}/"

python3 -m venv "${TARGET}/venv"
"${TARGET}/venv/bin/pip" install --upgrade pip >/dev/null
"${TARGET}/venv/bin/pip" install -r "${TARGET}/aegis_server/requirements.txt"

if [[ ! -f /etc/aegis/server.env ]]; then
  cp "${REPO_ROOT}/.env.example" /etc/aegis/server.env
  echo "AEGIS_LOG_DIR=/var/log/aegisnode" >> /etc/aegis/server.env
  chmod 600 /etc/aegis/server.env
  echo "[WARN] Created /etc/aegis/server.env — update AEGIS_SECRET_KEY, AEGIS_ENROLL_KEY, and AEGIS_ADMIN_PASSWORD before production use!"
fi

chown -R aegis:aegis "${TARGET}" /var/log/aegisnode
chmod 600 /etc/aegis/server.env

cp "${REPO_ROOT}/deploy/aegis-server.service" /etc/systemd/system/aegis-server.service
systemctl daemon-reload
systemctl enable aegis-server.service
systemctl restart aegis-server.service
systemctl --no-pager status aegis-server.service || true
