#!/usr/bin/env bash
# Optional Obscura Browser Installer (THIRD-PARTY — UNVERIFIED until you test it on your server).
#
# HARD LIMITS:
# - Requires a PINNED release version AND expected SHA-256 checksum (fails closed if missing).
# - Binds `obscura serve` to 127.0.0.1 ONLY with a Bearer token, running as non-root user.
# - Stealth mode is NEVER enabled and evasion proxies are NEVER configured.
set -euo pipefail

OBSCURA_VERSION="${OBSCURA_VERSION:-}"
OBSCURA_SHA256="${OBSCURA_SHA256:-}"
OBSCURA_BASE_URL="${OBSCURA_BASE_URL:-}"
INSTALL_DIR="${INSTALL_DIR:-/opt/obscura}"
ARO_USER="${ARO_USER:-aro}"

if [ -z "${OBSCURA_VERSION}" ] || [ -z "${OBSCURA_SHA256}" ] || [ -z "${OBSCURA_BASE_URL}" ]; then
  echo "FAIL CLOSED: Set OBSCURA_VERSION, OBSCURA_SHA256, and OBSCURA_BASE_URL explicitly before running." >&2
  echo "NOTE: Obscura is a third-party binary and is UNVERIFIED until you pin and inspect its release checksum." >&2
  exit 1
fi

ARCH="$(uname -m)"
case "${ARCH}" in
  x86_64|amd64) ARCH_TAG="amd64" ;;
  aarch64|arm64) ARCH_TAG="arm64" ;;
  *) echo "Unsupported architecture: ${ARCH}" >&2; exit 1 ;;
esac

URL="${OBSCURA_BASE_URL%/}/obscura-${OBSCURA_VERSION}-linux-${ARCH_TAG}.tar.gz"
TMP_TGZ="$(mktemp)"
trap 'rm -f "${TMP_TGZ}"' EXIT

echo "Downloading pinned Obscura ${OBSCURA_VERSION} (${ARCH_TAG})..."
curl -fsSL "${URL}" -o "${TMP_TGZ}"

echo "Verifying SHA-256 checksum (fail closed)..."
ACTUAL="$(sha256sum "${TMP_TGZ}" | awk '{print $1}')"
if [ "${ACTUAL}" != "${OBSCURA_SHA256}" ]; then
  echo "CHECKSUM MISMATCH! expected=${OBSCURA_SHA256} actual=${ACTUAL}" >&2
  exit 1
fi

mkdir -p "${INSTALL_DIR}"
tar -xzf "${TMP_TGZ}" -C "${INSTALL_DIR}"
chmod 755 "${INSTALL_DIR}/obscura"
chown -R "${ARO_USER}:${ARO_USER}" "${INSTALL_DIR}"

cat <<EOF
Obscura installed to ${INSTALL_DIR}/obscura (SHA-256 verified).
Create a non-root systemd unit running loopback-only with token (stealth mode OFF):

[Unit]
Description=Obscura CDP Browser (loopback only, stealth off)
After=network.target

[Service]
User=${ARO_USER}
Environment=OBSCURA_TOKEN=<set-in-env-file>
ExecStart=${INSTALL_DIR}/obscura serve --host 127.0.0.1 --port 9222
Restart=always
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
EOF
