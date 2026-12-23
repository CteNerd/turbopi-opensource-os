#!/bin/sh
# Runs ON the robot, from the RAM-backed run directory. Records pid + kernel start time, then
# exec()s the service so the recorded pid IS the Python process.
# usage: remote_run.sh DEVICE PORT
cd "$(dirname "$0")" || exit 1
A=$(ip -4 -o addr show wlan0 | awk '{print $4}' | cut -d/ -f1 | head -1)
[ -n "$A" ] || { echo "no wlan0 IPv4 address" >&2; exit 1; }
echo "$$ $(awk '{print $22}' /proc/$$/stat)" > pid
PYTHONDONTWRITEBYTECODE=1 exec python3 src/camera/server.py --backend opencv --device "$1" --host "$A" --port "$2" \
  --allow-lan --tls-cert server.pem --tls-key server.key --token-file token --width 640 --height 480 --fps 15
