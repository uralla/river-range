#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
[[ $PWD == /mnt/nod/river-range/git ]]
mountpoint -q /mnt/nod
/usr/bin/python3 -c 'from osgeo import ogr'
systemd-run --user --collect --unit=river-range-water-check --working-directory="$PWD" \
    -p Nice=12 -p IOSchedulingClass=idle -p UMask=0077 \
    /usr/bin/python3 -u "$PWD/tools/recheck_water.py" "$@"
echo 'Журнал  journalctl --user -fu river-range-water-check.service -o cat'
