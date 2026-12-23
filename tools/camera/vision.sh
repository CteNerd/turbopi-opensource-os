#!/bin/sh
# JARVIS Vision (MVP 1) operator helper, run from the Mac. L0: read-only camera, RAM-only on the robot.
# Usage: JARVIS_CAMERA_PKI=<dir> tools/camera/vision.sh start|stop|clean|status|url
# <dir> holds ca.pem, server.pem, server.key, token (mode 600). It lives outside the repo. Never commit it.
# start  deploys the camera code and credentials to tmpfs on the robot and runs the service (no sudo, no unit).
# stop   kills the service. clean = stop + remove the tmpfs directory. A reboot also clears it.
set -eu
HOST=${JARVIS_SSH_HOST:-jarvis-bot}
NAME=${JARVIS_CAMERA_NAME:-raspberrypi.local}
PORT=${JARVIS_CAMERA_PORT:-8090}
DEV=${JARVIS_CAMERA_DEVICE:-0}
PKI=${JARVIS_CAMERA_PKI:?set JARVIS_CAMERA_PKI to the directory with ca.pem server.pem server.key token}
RD=/dev/shm/jarvis-vision
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
SSH="ssh -o BatchMode=yes -o ConnectTimeout=8 $HOST"

check_pki() {
  for f in ca.pem server.pem server.key token; do [ -f "$PKI/$f" ] || { echo "missing $PKI/$f" >&2; exit 1; }; done
  [ "$(stat -f %Lp "$PKI/token" 2>/dev/null || stat -c %a "$PKI/token")" = 600 ] || { echo "token must be mode 600" >&2; exit 1; }
}
running() { $SSH "[ -f $RD/pid ] && kill -0 \$(cat $RD/pid) 2>/dev/null"; }

case "${1:-}" in
  start)
    check_pki
    if running; then echo "already running"; exit 0; fi
    STAGE=$(mktemp -d); chmod 700 "$STAGE"; trap 'rm -rf "$STAGE"' EXIT
    git -C "$ROOT" archive HEAD src/camera src/hal src/config | tar -x -C "$STAGE"
    cp "$PKI/server.pem" "$PKI/server.key" "$PKI/token" "$STAGE/"
    tar -C "$STAGE" -cf - . | $SSH "umask 077; rm -rf $RD; mkdir $RD && cd $RD && tar xf - && chmod 700 $RD && chmod 600 server.key token server.pem"
    $SSH "cd $RD && A=\$(ip -4 -o addr show wlan0 | awk '{print \$4}' | cut -d/ -f1 | head -1) && [ -n \"\$A\" ] && \
      PYTHONDONTWRITEBYTECODE=1 nohup python3 src/camera/server.py --backend opencv --device $DEV --host \$A --port $PORT \
      --allow-lan --tls-cert server.pem --tls-key server.key --token-file token --width 640 --height 480 --fps 15 \
      > run.log 2>&1 < /dev/null & echo \$! > $RD/pid"
    sleep 3; "$0" status ;;
  stop)
    $SSH "[ -f $RD/pid ] && kill \$(cat $RD/pid) 2>/dev/null; echo stopped" ;;
  clean)
    $SSH "[ -f $RD/pid ] && kill \$(cat $RD/pid) 2>/dev/null; rm -rf $RD; echo cleaned" ;;
  status)
    check_pki
    running && echo "process: running" || { echo "process: not running"; exit 1; }
    curl -s -m 5 --cacert "$PKI/ca.pem" -H "Authorization: Bearer $(cat "$PKI/token")" "https://$NAME:$PORT/status"; echo ;;
  url) echo "https://$NAME:$PORT/" ;;
  *) echo "usage: $0 start|stop|clean|status|url" >&2; exit 2 ;;
esac
