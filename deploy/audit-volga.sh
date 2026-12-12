#!/usr/bin/env bash
# Read finished Volga outputs. Never activate a map or start ranking.
set -euo pipefail
cd "$(dirname "$0")/.."
work=$(cd ../work && pwd)
[[ "$work" != /mnt/nod/* ]] || mountpoint -q /mnt/nod
if (( $# > 0 )); then
  src=$(realpath -e "$1")
elif [[ -d "$work/processing/volga" ]]; then
  src="$work/processing/volga"
else
  runs=()
  for d in "$work"/volga-lazy.*; do
    if [[ -s "$d/basin/raw-waterways.gpkg" && -s "$d/fine/01-ranked/01-ranked.gpkg" && -s "$d/coarse/01-ranked/01-ranked.gpkg" ]]; then
      runs+=("$d")
    fi
  done
  if (( ${#runs[@]} != 1 )); then
    printf 'Укажите один готовый каталог work/volga-lazy.* первым аргументом. Найдено %s\n' "${#runs[@]}" >&2
    printf '%s\n' "${runs[@]}" >&2
    exit 1
  fi
  src=${runs[0]}
fi
echo "Сравниваю $src"
out=$(mkdir -p "$work/reports" && mktemp -d "$work/reports/volga-audit.XXXXXXXX")
/usr/bin/python3 tools/volga_audit.py "$src" "$out/report"
echo "Отчёт $out/report"
