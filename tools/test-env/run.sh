#!/bin/sh
# Run the test suite in the isolated Python 3.11 container: no network, no devices, no privileges.
# Usage: tools/test-env/run.sh [pytest args...]   (default: python -m pytest src)
set -eu
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
exec docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges \
  -e PYTHONDONTWRITEBYTECODE=1 -v "$ROOT":/work -w /work jarvis-test-py311 \
  python -m pytest -p no:cacheprovider "${@:-src}"
