#!/bin/sh
# MVP 2 local demonstration (L1 simulation only). Uses the approved Python 3.11 test image; publishes the two
# ports on the HOST LOOPBACK only. Usage: tools/demo/teleop_demo.sh   then open http://127.0.0.1:8088/
set -eu
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
IMAGE=${JARVIS_TEST_IMAGE:-jarvis-test-py311}
exec docker run --rm --init --name jarvis-teleop-demo --cap-drop ALL --security-opt no-new-privileges --user "$(id -u):$(id -g)" -e HOME=/tmp \
  -e PYTHONDONTWRITEBYTECODE=1 -v "$ROOT":/work:ro -w /work \
  -p 127.0.0.1:8088:8088 -p 127.0.0.1:8766:8766 "$IMAGE" python tools/demo/teleop_demo.py --relay
