#!/usr/bin/env bash
# Keep an expensive one-off run independent of the SSH session.
set -euo pipefail
cd "$(dirname "$0")/.."
mountpoint -q /mnt/nod || { echo "NOD не смонтирован" >&2; exit 1; }
args=("$@")
if (( $# == 0 )); then args=(--days 1 --waterways); fi
unit=river-range-planet-bench
sudo systemd-run --unit="$unit" --service-type=exec --collect \
  -p "User=$(id -un)" -p "WorkingDirectory=$PWD" \
  -p Nice=12 -p IOSchedulingClass=best-effort -p IOSchedulingPriority=6 \
  -p MemoryHigh=60% -p MemoryMax=75% \
  /usr/bin/python3 -u "$PWD/tools/planet_diff_bench.py" "${args[@]}"
echo "Журнал: sudo journalctl -fu $unit.service -o cat"
