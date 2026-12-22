#!/bin/sh
# Run the test suite in the isolated Python 3.11 container: no network, no devices, no privileges.
# Usage: tools/test-env/run.sh [pytest args...]   (default: python -m pytest src)
# CI uses this same script (CR-01). Never add --privileged, --device, --cap-add or a network.
set -eu
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
IMAGE=${JARVIS_TEST_IMAGE:-jarvis-test-py311}
exec docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges \
  --user "$(id -u):$(id -g)" -e HOME=/tmp \
  -e PYTHONDONTWRITEBYTECODE=1 -v "$ROOT":/work -w /work "$IMAGE" \
  python -m pytest -p no:cacheprovider "${@:-src}"
