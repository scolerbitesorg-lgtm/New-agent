#!/usr/bin/env bash
# ARO Installer for Ubuntu/Debian Linux Servers (16GB RAM, 4 Cores) and Termux
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
echo "[ARO] Installing from ${ROOT_DIR}"

if [ -d "/data/data/com.termux" ] || [ -n "${TERMUX_VERSION:-}" ]; then
  echo "[ARO] Termux detected."
  echo "Run manually if missing: pkg install python nodejs-lts git"
  mkdir -p "${HOME}/.aro"
  echo "[ARO] Workspace ready at ${HOME}/.aro (or set ARO_HOME)"
else
  echo "[ARO] Linux server detected. Provisioning /agent..."
  if [ "$(id -u)" -eq 0 ]; then
    mkdir -p /agent/{skills,memory,tasks,vault,logs,code,profiles,artifacts}
    apt-get update && apt-get install -y python3 python3-venv python3-pip git curl ffmpeg
    python3 -m venv /agent/.venv
    /agent/.venv/bin/pip install --upgrade pip
    /agent/.venv/bin/pip install -r "${ROOT_DIR}/core/requirements.txt"
    /agent/.venv/bin/playwright install chromium
    /agent/.venv/bin/playwright install-deps chromium || true
  else
    echo "Run as root (sudo) to provision /agent and system packages, or set ARO_HOME=~/.aro"
  fi
fi

if command -v pnpm >/dev/null 2>&1; then
  (cd "${ROOT_DIR}/gateway" && pnpm install)
fi

if [ ! -f "${ROOT_DIR}/.env" ]; then
  cp "${ROOT_DIR}/.env.example" "${ROOT_DIR}/.env"
  TOKEN="$(python3 -c 'import secrets; print(secrets.token_hex(24))')"
  python3 - "${ROOT_DIR}/.env" "${TOKEN}" <<'EOF'
import sys
env_path, token = sys.argv[1], sys.argv[2]
lines = open(env_path, encoding="utf-8").read().splitlines()
out = []
for line in lines:
    if line.startswith("ARO_GATEWAY_TOKEN="):
        out.append(f"ARO_GATEWAY_TOKEN={token}")
    else:
        out.append(line)
open(env_path, "w", encoding="utf-8").write("\n".join(out) + "\n")
EOF
  echo "[ARO] Created .env with a generated ARO_GATEWAY_TOKEN — add your free API keys."
fi

chmod +x "${ROOT_DIR}/aro"
echo "[ARO] Done! Start with: ${ROOT_DIR}/aro start"
