#!/bin/sh
# Runs ON the robot, from the RAM-backed run directory. Shipped by vision.sh start.
# alive | stop | clean. Identity is the recorded pid AND its kernel start time AND the command line,
# so a reused pid or a stale pid file never causes an unrelated process to be signalled.
RD=$(cd "$(dirname "$0")" && pwd)
alive() {
  [ -f "$RD/pid" ] || return 1
  P=; T=; read P T < "$RD/pid" || true
  [ -n "$P" ] && [ -n "$T" ] || return 1
  [ "$(awk '{print $22}' "/proc/$P/stat" 2>/dev/null)" = "$T" ] || return 1
  tr '\0' ' ' < "/proc/$P/cmdline" 2>/dev/null | grep -q 'src/camera/server.py'
}
stop() {
  if alive; then
    kill "$P"
    i=0; while alive && [ "$i" -lt 20 ]; do sleep 0.25; i=$((i + 1)); done
    if alive; then echo "service did not exit; nothing removed" >&2; return 1; fi
  fi
  rm -f "$RD/pid"
}
case "${1:-}" in
  alive) alive ;;
  stop) stop && echo stopped ;;
  clean) stop && cd / && rm -rf "$RD" && echo cleaned ;;
  *) echo "usage: $0 alive|stop|clean" >&2; exit 2 ;;
esac
