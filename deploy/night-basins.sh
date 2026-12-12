#!/usr/bin/env bash
set -euo pipefail
repo=$(cd -- "$(dirname "$0")/.." && pwd)
cd "$repo"
if [[ "$repo" == /mnt/nod/* ]]; then
    mountpoint -q /mnt/nod || { echo "NOD не смонтирован"; exit 1; }
fi
for tool in ogr2ogr osmium curl; do command -v "$tool" >/dev/null; done
/usr/bin/python3 -c 'from osgeo import ogr,gdal'
systemd-run --user --collect --unit=river-range-basins --working-directory="$repo" \
    -p Nice=12 -p IOSchedulingClass=idle -p UMask=0077 \
    /usr/bin/python3 -u "$repo/tools/night_basins.py" "$@"
echo 'Журнал: journalctl --user -fu river-range-basins.service -o cat'
