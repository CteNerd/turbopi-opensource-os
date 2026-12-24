#!/bin/sh
# MVP 2 local demonstration (L1 simulation only). Uses the approved Python 3.11 test image; publishes the two
# ports on the HOST LOOPBACK only. Usage: tools/demo/teleop_demo.sh   then open http://127.0.0.1:8088/
#
# Optional: show the REAL robot camera next to SIMULATED driving/telemetry (read-only video; needs owner approval first,
# see docs/revival/MVP2_LIVE_CAMERA_WITH_SIM_DRIVE.md). Nothing private is stored in the repo; all three come from your shell:
#   JARVIS_LIVE_CAMERA_URL=https://<robot-name>:<port>   JARVIS_CAMERA_PKI=<private dir with ca.pem and token>
#   JARVIS_CAMERA_HOST_MAP=<robot-name>:<address>        (container name resolution; mDNS does not work in a container)
# The motion path stays on the simulated board; the container gets the CA and token read-only and no robot credentials.
set -eu
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
IMAGE=${JARVIS_TEST_IMAGE:-jarvis-test-py311}
# Positional arguments only (no word splitting, no eval): private paths may contain spaces.
set -- run --rm --init --name jarvis-teleop-demo --cap-drop ALL --security-opt no-new-privileges --user "$(id -u):$(id -g)" -e HOME=/tmp \
  -e PYTHONDONTWRITEBYTECODE=1 -v "$ROOT":/work:ro
APP_ARGS=
if [ -n "${JARVIS_LIVE_CAMERA_URL:-}" ]; then
  : "${JARVIS_CAMERA_PKI:?set JARVIS_CAMERA_PKI to the private directory holding ca.pem and token}"
  if [ ! -r "$JARVIS_CAMERA_PKI/ca.pem" ] || [ ! -r "$JARVIS_CAMERA_PKI/token" ]; then echo "ca.pem and token must exist in JARVIS_CAMERA_PKI" >&2; exit 2; fi
  set -- "$@" -v "$JARVIS_CAMERA_PKI/ca.pem:/camera/ca.pem:ro" -v "$JARVIS_CAMERA_PKI/token:/camera/token:ro"
  if [ -n "${JARVIS_CAMERA_HOST_MAP:-}" ]; then set -- "$@" --add-host "$JARVIS_CAMERA_HOST_MAP"; fi
  APP_ARGS=live
fi
set -- "$@" -w /work -p 127.0.0.1:8088:8088 -p 127.0.0.1:8766:8766 "$IMAGE" python tools/demo/teleop_demo.py --relay
if [ -n "$APP_ARGS" ]; then
  set -- "$@" --live-camera-url "$JARVIS_LIVE_CAMERA_URL" --live-camera-token-file /camera/token --live-camera-ca-file /camera/ca.pem
fi
exec docker "$@"
