#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUNDLE_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
AGENT_DIR="${BUNDLE_ROOT}/aegis_agent"

if [[ -f "${BUNDLE_ROOT}/config/agent.json" ]]; then
  export AEGIS_AGENT_CONFIG="${BUNDLE_ROOT}/config/agent.json"
fi

cd "${AGENT_DIR}"
if [[ -x "${BUNDLE_ROOT}/venv/bin/python" ]]; then
  exec "${BUNDLE_ROOT}/venv/bin/python" -m agent.main "$@"
else
  exec python3 -m agent.main "$@"
fi
