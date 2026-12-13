#!/usr/bin/env bash
set -euo pipefail
repo=$(cd -- "$(dirname "$0")/.." && pwd)
cd "$repo"
if [[ "$repo" == /mnt/nod/* ]]; then
    mountpoint -q /mnt/nod || { echo "NOD не смонтирован"; exit 1; }
fi
for tool in ogr2ogr osmium curl; do command -v "$tool" >/dev/null; done
/usr/bin/python3 -c 'from osgeo import ogr,gdal'
script=night_basins.py
unit=river-range-basins
if [[ ${1:-} == --geofabrik ]]; then
    shift
    script=geofabrik.py
    unit=river-range-geofabrik
fi
systemd-run --user --collect --unit="$unit" --working-directory="$repo" \
    -p Nice=12 -p IOSchedulingClass=idle -p UMask=0077 \
    /usr/bin/python3 -u "$repo/tools/$script" "$@"
echo "Журнал: journalctl --user -fu ${unit}.service -o cat"
