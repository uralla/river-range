#!/usr/bin/env bash
set -euo pipefail
repo=$(cd -- "$(dirname "$0")/.." && pwd)
[[ "$repo" != /mnt/nod/* ]] || mountpoint -q /mnt/nod
[[ $# == 1 && $1 =~ ^[0-9]{6}$ ]] || { echo "Укажите снимок ГГММДД"; exit 1; }
test -s "$repo/../work/national/$1/masks/plan.json" || { echo "Нет плана водосборов"; exit 1; }
systemd-run --user --collect --unit=river-range-audit --working-directory="$repo" \
    -p Nice=15 -p IOSchedulingClass=idle -p CPUQuota=75% -p UMask=0077 \
    /usr/bin/python3 -u "$repo/tools/network_audit.py" --snapshot "$1"
echo "Журнал — journalctl --user -fu river-range-audit.service -o cat"
