#!/usr/bin/env bash
# Read-only audit of a completed ranked GeoPackage; never publish or recalculate.
set -euo pipefail
repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
project=$(cd -- "$repo/.." && pwd)
work="$project/work"
ranked=${1:-"$work/processing/russia/ranked.gpkg"}
test -s "$ranked" || { echo "Не найден ранговый GeoPackage: $ranked" >&2; exit 1; }
cache="$work/data/static/hydrorivers"
dir=HydroRIVERS_v10_eu_shp
archive="${dir}.zip"
source="$cache/$dir/HydroRIVERS_v10_eu.shp"
mkdir -p "$cache"
(
  flock -x 9
  if [[ ! -s "$source" ]]; then
    tmp=$(mktemp -d "$cache/.download.XXXXXX")
    trap 'rm -rf -- "$tmp"' EXIT
    echo 'Загружаю HydroRIVERS Europe v1 (один раз).'
    curl --fail --location --proto '=https' --proto-redir '=https' --connect-timeout 10 --max-time 180 \
      "https://data.hydrosheds.org/file/HydroRIVERS/$archive" -o "$tmp/$archive"
    (
      cd -- "$tmp"
      printf '%s  %s\n' '500da7d36ceee0aa4c82dd625f5c53d80ba2f7ac14ad022cd3a6601bf55068e5' "$archive" | sha256sum -c -
      unzip -q "$archive"
      test -s "$dir/HydroRIVERS_v10_eu.shp"
      mv -nT -- "$dir" "$cache/$dir"
    )
  fi
) 9>"$cache/download.lock"
run=$(mkdir -p "$work/reports" && mktemp -d "$work/reports/volga-hydrorivers.XXXXXX")
printf 'Отчёт будет здесь: %s/hydrorivers-review.geojson\n' "$run"
/usr/bin/python3 -u "$repo/tools/hydrorivers_review.py" \
  --hydro "$source" --ranked "$ranked" \
  --controls "$repo/data-reference/volga-hydrorivers-controls.json" \
  --output "$run/hydrorivers-review.geojson"
