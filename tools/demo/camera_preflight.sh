#!/bin/sh
# Local, read-only preflight for the live-camera demo (docs/revival/MVP2_LIVE_CAMERA_WITH_SIM_DRIVE.md). L0.
# It checks only this Mac: structure of the environment values, private-file placement/ownership/permissions, the local Docker
# endpoint and approved test image, and free loopback ports. It sends NOTHING to the robot, starts, pulls and builds nothing,
# and never prints a user-provided value, path, token or address. A check that cannot be performed is a FAILURE, never a pass.
# Usage: JARVIS_LIVE_CAMERA_URL=https://<robot-name>[:<port>] JARVIS_CAMERA_PKI=<dir> [JARVIS_CAMERA_HOST_MAP=<name>:<ipv4>] tools/demo/camera_preflight.sh
set -u
ROOT=$(cd "$(dirname "$0")/../.." && pwd -P)
APPROVED_IMAGE=jarvis-test-py311
FAIL=0
ok()  { printf 'ok    %s\n' "$1"; }
bad() { printf 'FAIL  %s\n' "$1"; FAIL=1; }

# numeric stat helpers: GNU first (its -f means filesystem status), BSD second; anything non-numeric is "cannot verify"
num() { case "$1" in ''|*[!0-9]*) return 1 ;; *) printf '%s' "$1" ;; esac; }
mode_of() { v=$(stat -c '%a' "$1" 2>/dev/null) || v=$(stat -f '%Lp' "$1" 2>/dev/null) || return 1; num "$v"; }
uid_of()  { v=$(stat -c '%u' "$1" 2>/dev/null) || v=$(stat -f '%u' "$1" 2>/dev/null) || return 1; num "$v"; }
ME=$(id -u 2>/dev/null) || ME=""
num "$ME" >/dev/null 2>&1 || { bad "cannot determine the current user"; ME=""; }

# ---- URL: https://host[:port] only (no credentials, path, query or fragment)
URL_HOST=""
URL="${JARVIS_LIVE_CAMERA_URL:-}"
if [ -z "$URL" ]; then bad "camera URL is not set"
elif printf '%s' "$URL" | grep -Eq '^https://[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?(:[0-9]{1,5})?$'; then
  hp=${URL#https://}; URL_HOST=${hp%%:*}
  case "$hp" in *:*) port=${hp##*:}; if [ "$port" -ge 1 ] && [ "$port" -le 65535 ]; then ok "camera URL is a well-formed https host:port"; else bad "camera URL port is out of range"; fi ;;
    *) ok "camera URL is a well-formed https host" ;; esac
else bad "camera URL is malformed (need https://host[:port], no credentials, path, query or fragment)"; fi

# ---- host map: name:ipv4, and the name must be the URL host
if [ -n "${JARVIS_CAMERA_HOST_MAP:-}" ]; then
  M="$JARVIS_CAMERA_HOST_MAP"
  if printf '%s' "$M" | grep -Eq '^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?:([0-9]{1,3}\.){3}[0-9]{1,3}$' \
     && printf '%s' "${M##*:}" | awk -F. '{for(i=1;i<=4;i++) if ($i+0>255) exit 1}'; then
    [ -n "$URL_HOST" ] && [ "${M%%:*}" = "$URL_HOST" ] && ok "host map is name:ipv4 and matches the URL host" || bad "host map name does not match the URL host"
  else bad "host map is malformed (need name:ipv4)"; fi
fi

# ---- private directory and files
PKI="${JARVIS_CAMERA_PKI:-}"
if [ -z "$PKI" ]; then bad "private directory is not set"
elif [ -L "$PKI" ]; then bad "private directory is a symbolic link"
elif [ ! -d "$PKI" ]; then bad "private directory is not a directory"
else
  REAL=$(cd "$PKI" 2>/dev/null && pwd -P) || REAL=""
  if [ -z "$REAL" ]; then bad "private directory cannot be resolved"
  else
    case "$REAL/" in "$ROOT"/*) bad "private directory is inside the repository" ;; *) ok "private directory is outside the repository" ;; esac
    dm=$(mode_of "$REAL") && du=$(uid_of "$REAL") || { dm=""; du=""; bad "cannot read the private directory's mode or owner"; }
    if [ -n "$dm" ]; then
      [ "$dm" = 700 ] && ok "private directory mode is 700" || bad "private directory mode must be exactly 700"
      [ -n "$ME" ] && [ "$du" = "$ME" ] && ok "private directory is owned by the current user" || bad "private directory is not owned by the current user"
    fi
    for f in ca.pem token; do
      p="$REAL/$f"
      if [ -L "$p" ]; then bad "$f is a symbolic link"; continue; fi
      if [ ! -f "$p" ]; then bad "$f is missing or not a regular file"; continue; fi
      if [ ! -r "$p" ]; then bad "$f is not readable"; continue; fi
      fm=$(mode_of "$p") && fu=$(uid_of "$p") || { bad "cannot read $f mode or owner"; continue; }
      [ "$fm" = 600 ] && ok "$f mode is 600" || bad "$f mode must be exactly 600"
      [ -n "$ME" ] && [ "$fu" = "$ME" ] && ok "$f is owned by the current user" || bad "$f is not owned by the current user"
    done
    if [ -f "$REAL/token" ] && [ ! -L "$REAL/token" ]; then
      [ "$(tr -d ' \t\r\n' < "$REAL/token" 2>/dev/null | wc -c | tr -d ' ')" -gt 0 ] && ok "token is not empty" || bad "token is empty"
    fi
    if [ -f "$REAL/ca.pem" ] && [ ! -L "$REAL/ca.pem" ]; then
      begins=$(grep -c '^-----BEGIN ' "$REAL/ca.pem" 2>/dev/null); certs=$(grep -c '^-----BEGIN CERTIFICATE-----$' "$REAL/ca.pem" 2>/dev/null)
      if [ "${begins:-0}" -ge 1 ] && [ "${begins:-0}" = "${certs:-0}" ]; then
        if command -v openssl >/dev/null 2>&1; then
          openssl x509 -in "$REAL/ca.pem" -noout >/dev/null 2>&1 && ok "ca.pem holds certificate blocks only and parses" || bad "ca.pem does not parse as a certificate"
        else bad "cannot verify ca.pem (openssl not found)"; fi
      else bad "ca.pem must contain certificate blocks only"; fi
    fi
  fi
fi

# ---- Docker: local endpoint only, approved image, nothing else running. Every inspection must succeed to count.
[ "${JARVIS_TEST_IMAGE:-$APPROVED_IMAGE}" = "$APPROVED_IMAGE" ] && ok "approved test image name in use" || bad "JARVIS_TEST_IMAGE is not the approved image"
if [ -n "${DOCKER_HOST:-}" ]; then bad "DOCKER_HOST is set; only the local default endpoint is allowed"
elif ! command -v docker >/dev/null 2>&1; then bad "docker not found: cannot verify the image or running containers"
else
  ctx=$(docker context show 2>/dev/null) || ctx=""
  host=$(docker context inspect --format '{{.Endpoints.docker.Host}}' "$ctx" 2>/dev/null) || host=""
  case "$host" in unix://*) ok "docker endpoint is local" ;; "") bad "cannot determine the docker endpoint" ;; *) bad "docker endpoint is not a local socket" ;; esac
  case "$host" in unix://*)
    if docker image inspect --format '{{.Id}}' "$APPROVED_IMAGE" >/dev/null 2>&1; then ok "approved test image is present locally"; else bad "approved test image not found locally (nothing is pulled here)"; fi
    if names=$(docker ps --format '{{.Names}}' 2>/dev/null); then
      printf '%s\n' "$names" | grep -qx jarvis-teleop-demo && bad "a demo container is already running" || ok "no demo container running"
    else bad "cannot list running containers"; fi ;;
  esac
fi

# ---- loopback ports: bind test; "in use" and "cannot check" are both failures
for port in 8088 8766; do
  if ! command -v python3 >/dev/null 2>&1; then bad "cannot check loopback ports (python3 not found)"; break; fi
  python3 -c 'import socket,sys
s=socket.socket()
try:
    s.bind(("127.0.0.1",int(sys.argv[1])))
except OSError as e:
    sys.exit(3 if e.errno in (48,98) else 4)
' "$port" >/dev/null 2>&1
  case $? in 0) ok "loopback port $port is free" ;; 3) bad "loopback port $port is in use" ;; *) bad "cannot check loopback port $port" ;; esac
done
echo
if [ "$FAIL" -eq 0 ]; then echo "Preflight passed. This did not contact the robot. Follow the runbook approvals before starting anything."; else echo "Preflight failed. Nothing was started."; fi
exit "$FAIL"
