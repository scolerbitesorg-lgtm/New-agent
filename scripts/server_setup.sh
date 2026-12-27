#!/usr/bin/env bash
# ARO Linux Server Setup Script (idempotent, run as root/sudo on Ubuntu/Debian VPS).
# Does NOT ask for API keys and does NOT overwrite an existing .env file.
set -euo pipefail

ARO_USER="${ARO_USER:-aro}"
ARO_DIR="${ARO_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
AGENT_HOME="${ARO_HOME:-/agent}"
VENV_DIR="${ARO_DIR}/.venv"

echo "=== [1/7] Checking system packages ==="
if command -v apt-get >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -y
  apt-get install -y --no-install-recommends \
    python3 python3-venv python3-pip \
    xvfb curl git ca-certificates espeak-ng ffmpeg
else
  echo "WARNING: apt-get not found; ensure python3, venv, xvfb, git, curl, espeak-ng are installed."
fi

echo "=== [2/7] Checking Node.js & pnpm ==="
if ! command -v node >/dev/null 2>&1; then
  echo "Installing Node.js 22 LTS..."
  curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
  apt-get install -y nodejs
fi
if ! command -v pnpm >/dev/null 2>&1; then
  npm install -g pnpm
fi
echo "Node: $(node -v) | pnpm: $(pnpm -v)"

echo "=== [3/7] Creating non-root user '${ARO_USER}' and ${AGENT_HOME} ==="
if ! id -u "${ARO_USER}" >/dev/null 2>&1; then
  useradd --create-home --shell /bin/bash "${ARO_USER}"
  echo "Created user ${ARO_USER}"
else
  echo "User ${ARO_USER} already exists (ok)"
fi
mkdir -p "${AGENT_HOME}"/{skills,skills_vault,memory,tasks,vault,logs,code,profiles,artifacts}
chown -R "${ARO_USER}:${ARO_USER}" "${AGENT_HOME}"

echo "=== [4/7] Creating Python venv & installing optional server deps ==="
if [ ! -d "${VENV_DIR}" ]; then
  python3 -m venv "${VENV_DIR}"
fi
"${VENV_DIR}/bin/pip" install --upgrade pip
"${VENV_DIR}/bin/pip" install cryptography playwright httpx psutil pypdf

echo "=== [5/7] Installing Chromium + OS dependencies for Playwright ==="
"${VENV_DIR}/bin/playwright" install --with-deps chromium

echo "=== [6/7] Optional rootless Docker / Podman check (recommended for code_run sandbox) ==="
if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  echo "Docker OK: $(docker --version)"
  echo "NOTE: Do NOT add '${ARO_USER}' to the 'docker' group — the docker group is root-equivalent on the host."
  echo "Use rootless Docker (dockerd-rootless-setuptool.sh install) or Podman instead."
elif command -v podman >/dev/null 2>&1; then
  echo "Podman OK: $(podman --version) (rootless container engine available)"
else
  echo "No rootless Docker/Podman found. code_run will run in ARO_CODE_SANDBOX=local (node/js/ts require owner approval)."
fi

echo "=== [7/7] Preparing .env and permissions ==="
if [ ! -f "${ARO_DIR}/.env" ]; then
  cp "${ARO_DIR}/.env.example" "${ARO_DIR}/.env"
  chmod 600 "${ARO_DIR}/.env"
  echo "Created empty ${ARO_DIR}/.env from .env.example"
else
  echo "${ARO_DIR}/.env already exists (left untouched)"
fi
chmod +x "${ARO_DIR}/aro" "${ARO_DIR}/scripts/"*.sh 2>/dev/null || true
chown -R "${ARO_USER}:${ARO_USER}" "${ARO_DIR}"

cat <<EOF

====================================================================
ARO server setup complete!

Next steps:
  1. Edit ${ARO_DIR}/.env and add your own API keys (never paste keys in chat):
       nano ${ARO_DIR}/.env
  2. Run the full server proof suite as '${ARO_USER}':
       sudo -u ${ARO_USER} bash -lc 'cd ${ARO_DIR} && source .venv/bin/activate && ./scripts/prove_all.sh'
  3. (Optional) Enable rootless Docker or Podman for code_run sandbox (never add '${ARO_USER}' to the root-equivalent docker group):
       sudo -u ${ARO_USER} dockerd-rootless-setuptool.sh install   # or: sudo apt-get install -y podman
       sudo -u ${ARO_USER} docker pull python:3.12-slim node:22-slim alpine:3.20
  4. See ${ARO_DIR}/RUN_ON_SERVER.md for the exact 10-command guide.
====================================================================
EOF
