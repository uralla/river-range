#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ ${1:-} == stop ]]; then
    exec systemctl --user stop river-range-warm.service
fi
systemctl --user is-active --quiet river-range-map.service
exec systemd-run --user --unit=river-range-warm --service-type=exec --collect \
    --working-directory="$PWD" -p Nice=15 -p IOSchedulingClass=idle \
    /usr/bin/python3 -u "$PWD/web/warm.py"
