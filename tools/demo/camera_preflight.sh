#!/bin/sh
# Local, read-only preflight for the live-camera demo (docs/revival/MVP2_LIVE_CAMERA_WITH_SIM_DRIVE.md). L0.
# It checks only this Mac: environment values, private-file locations and permissions, the approved test image and free loopback ports.
# It sends NOTHING to the robot, opens no connection to it, starts no container and prints no secret, address or token.
# Usage: JARVIS_LIVE_CAMERA_URL=https://<robot-name>:<port> JARVIS_CAMERA_PKI=<dir> [JARVIS_CAMERA_HOST_MAP=<name>:<address>] tools/demo/camera_preflight.sh
set -u
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
FAIL=0
ok()   { printf 'ok    %s\n' "$1"; }
bad()  { printf 'FAIL  %s\n' "$1"; FAIL=1; }
mode() { stat -c '%a' "$1" 2>/dev/null || stat -f '%Lp' "$1" 2>/dev/null; }   # GNU first: its -f means filesystem status

case "${JARVIS_LIVE_CAMERA_URL:-}" in
  https://?*) ok "JARVIS_LIVE_CAMERA_URL is https" ;;
  "") bad "JARVIS_LIVE_CAMERA_URL is not set" ;;
  *) bad "JARVIS_LIVE_CAMERA_URL must start with https:// (plaintext is refused)" ;;
esac
case "${JARVIS_LIVE_CAMERA_URL:-}" in *@*|*\?*|*\#*) bad "JARVIS_LIVE_CAMERA_URL must not carry credentials, a query or a fragment" ;; esac

PKI="${JARVIS_CAMERA_PKI:-}"
if [ -z "$PKI" ]; then bad "JARVIS_CAMERA_PKI is not set"
elif [ ! -d "$PKI" ]; then bad "JARVIS_CAMERA_PKI is not a directory"
else
  REAL=$(cd "$PKI" && pwd -P)
  case "$REAL/" in "$ROOT"/*) bad "the private directory is inside the repository; move it out (nothing private may enter the repo)" ;; *) ok "private directory is outside the repository" ;; esac
  for f in ca.pem token; do
    if [ ! -r "$PKI/$f" ]; then bad "$f is missing or unreadable"
    else
      m=$(mode "$PKI/$f")
      case "$m" in *00) ok "$f present, permissions $m" ;; *) bad "$f permissions are $m; run chmod 600 on it" ;; esac
    fi
  done
  [ -s "$PKI/token" ] || bad "token is empty"
  grep -q 'BEGIN CERTIFICATE' "$PKI/ca.pem" 2>/dev/null && ok "ca.pem looks like a certificate" || bad "ca.pem does not look like a PEM certificate"
  grep -q 'PRIVATE KEY' "$PKI/ca.pem" 2>/dev/null && bad "ca.pem contains a private key; mount only the CA certificate"
fi

if [ -n "${JARVIS_CAMERA_HOST_MAP:-}" ]; then
  case "$JARVIS_CAMERA_HOST_MAP" in *:*) ok "JARVIS_CAMERA_HOST_MAP is name:address" ;; *) bad "JARVIS_CAMERA_HOST_MAP must be name:address" ;; esac
fi

IMAGE=${JARVIS_TEST_IMAGE:-jarvis-test-py311}
if command -v docker >/dev/null 2>&1; then
  docker image inspect "$IMAGE" >/dev/null 2>&1 && ok "approved test image present" || bad "test image $IMAGE is not present (build it per tools/test-env/README.md; nothing is pulled here)"
  if docker ps --format '{{.Names}}' 2>/dev/null | grep -qx jarvis-teleop-demo; then bad "a jarvis-teleop-demo container is already running; stop it first"; else ok "no demo container running"; fi
else bad "docker not found"; fi
for port in 8088 8766; do
  if nc -z 127.0.0.1 "$port" >/dev/null 2>&1; then bad "loopback port $port is already in use"; else ok "loopback port $port is free"; fi
done
echo
if [ "$FAIL" -eq 0 ]; then echo "Preflight passed. This did not contact the robot. Follow the runbook approvals before starting anything."; else echo "Preflight failed. Nothing was started."; fi
exit "$FAIL"
